"""Rank what is actually on the volume, and attribute growth between runs.

The default roots are the whole point of this module. Three cleanup sessions
in a row ran `du -sh $HOME`, concluded the problem was the music library, and
missed 260 GB sitting in /Library and /Applications. A scan that only looks
where you expect the problem to be will confirm whatever you already believed.

Growth attribution needs no daemon. Each scan writes a survey; comparing two
surveys says which directory grew. A background agent would be more automatic
and would also be one more launchd job that can die silently.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .types import state_dir
from .volume import Usage, free_bytes, measure, total_bytes

# Scanned in this order. `~` is expanded at call time.
DEFAULT_ROOTS = (
    "/Library",
    "/Applications",
    "~",
    "/Users/Shared",
    "/opt",
    "/usr/local",
)


@dataclass
class Entry:
    path: str
    real: int
    apparent: int
    files: int = 0
    dirs: int = 0
    sparse: int = 0
    multilinked: int = 0
    newest_mtime: Optional[float] = None

    def to_dict(self) -> Dict[str, object]:
        return {
            "path": self.path,
            "real": self.real,
            "apparent": self.apparent,
            "files": self.files,
            "dirs": self.dirs,
            "sparse": self.sparse,
            "multilinked": self.multilinked,
            "newest_mtime": self.newest_mtime,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, object]) -> "Entry":
        return cls(
            path=str(d["path"]),
            real=int(d.get("real", 0)),
            apparent=int(d.get("apparent", 0)),
            files=int(d.get("files", 0)),
            dirs=int(d.get("dirs", 0)),
            sparse=int(d.get("sparse", 0)),
            multilinked=int(d.get("multilinked", 0)),
            newest_mtime=d.get("newest_mtime"),  # type: ignore[arg-type]
        )


@dataclass
class Survey:
    """One scan's result, serialisable so a later run can diff against it."""

    taken_at: float
    free: int
    total: int
    roots: List[str] = field(default_factory=list)
    entries: List[Entry] = field(default_factory=list)

    def ranked(self, limit: Optional[int] = None) -> List[Entry]:
        ordered = sorted(self.entries, key=lambda e: e.real, reverse=True)
        return ordered[:limit] if limit else ordered

    def by_path(self) -> Dict[str, Entry]:
        return {entry.path: entry for entry in self.entries}

    def to_dict(self) -> Dict[str, object]:
        return {
            "taken_at": self.taken_at,
            "free": self.free,
            "total": self.total,
            "roots": self.roots,
            "entries": [e.to_dict() for e in self.entries],
        }

    @classmethod
    def from_dict(cls, d: Dict[str, object]) -> "Survey":
        return cls(
            taken_at=float(d.get("taken_at", 0.0)),
            free=int(d.get("free", 0)),
            total=int(d.get("total", 0)),
            roots=list(d.get("roots") or []),  # type: ignore[arg-type]
            entries=[Entry.from_dict(e) for e in d.get("entries") or []],  # type: ignore[union-attr]
        )


def scan(
    roots: Sequence[str] = DEFAULT_ROOTS,
    depth: int = 1,
    now: Optional[float] = None,
) -> Survey:
    """Measure each root's children down to `depth` levels.

    One `seen` set spans the whole scan, so a file reachable from two places
    is counted once. Without it, sibling totals can add up to more than the
    volume holds and the ranking becomes meaningless.
    """
    seen = set()  # type: Set[Tuple[int, int]]
    entries = []  # type: List[Entry]
    expanded = []  # type: List[str]

    for root in roots:
        path = os.path.abspath(os.path.expanduser(root))
        if not os.path.isdir(path):
            continue
        expanded.append(path)
        for target in _targets(path, depth):
            usage = measure(target, seen=seen)
            if usage.real == 0 and usage.files == 0:
                continue
            entries.append(
                Entry(
                    path=target,
                    real=usage.real,
                    apparent=usage.apparent,
                    files=usage.files,
                    dirs=usage.dirs,
                    sparse=usage.sparse,
                    multilinked=usage.multilinked,
                    newest_mtime=usage.newest_mtime,
                )
            )

    return Survey(
        taken_at=time.time() if now is None else now,
        free=free_bytes("/"),
        total=total_bytes("/"),
        roots=expanded,
        entries=entries,
    )


def _targets(root: str, depth: int) -> List[str]:
    """The paths to measure under `root`, `depth` levels down."""
    if depth <= 0:
        return [root]
    current = [root]
    for _ in range(depth):
        nxt = []  # type: List[str]
        for parent in current:
            try:
                children = sorted(os.scandir(parent), key=lambda e: e.name)
            except OSError:
                nxt.append(parent)
                continue
            found = False
            for child in children:
                try:
                    if child.is_dir(follow_symlinks=False):
                        nxt.append(child.path)
                        found = True
                    elif child.is_file(follow_symlinks=False):
                        # A large loose file at this level is a finding too.
                        nxt.append(child.path)
                        found = True
                except OSError:
                    continue
            if not found:
                nxt.append(parent)
        current = nxt
    return current


# ---------------------------------------------------------------------------
# persistence and growth
# ---------------------------------------------------------------------------


def survey_dir() -> str:
    return os.path.join(state_dir(), "surveys")


def save(survey: Survey, directory: Optional[str] = None) -> str:
    target_dir = directory or survey_dir()
    os.makedirs(target_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.localtime(survey.taken_at))
    path = os.path.join(target_dir, "%s.json" % stamp)
    with open(path, "w") as handle:
        json.dump(survey.to_dict(), handle, indent=1, sort_keys=True)
    return path


def load(path: str) -> Survey:
    with open(path, "r") as handle:
        return Survey.from_dict(json.load(handle))


def latest(directory: Optional[str] = None, before: Optional[str] = None) -> Optional[str]:
    """Most recent saved survey, optionally excluding one path."""
    target_dir = directory or survey_dir()
    try:
        names = sorted(n for n in os.listdir(target_dir) if n.endswith(".json"))
    except OSError:
        return None
    paths = [os.path.join(target_dir, n) for n in names]
    if before:
        paths = [p for p in paths if os.path.abspath(p) != os.path.abspath(before)]
    return paths[-1] if paths else None


@dataclass
class Growth:
    path: str
    before: int
    after: int

    @property
    def delta(self) -> int:
        return self.after - self.before

    @property
    def is_new(self) -> bool:
        return self.before == 0 and self.after > 0

    @property
    def is_gone(self) -> bool:
        return self.after == 0 and self.before > 0


def diff(old: Survey, new: Survey) -> List[Growth]:
    """Per-path change between two surveys, largest growth first.

    This answers the question a total cannot. The volume lost 50 GB in 16
    days; the per-path diff is what says the cause was render output in one
    project directory and not, as assumed, cache regrowth.
    """
    old_map = old.by_path()
    new_map = new.by_path()
    changes = []  # type: List[Growth]
    for path in set(old_map) | set(new_map):
        before = old_map[path].real if path in old_map else 0
        after = new_map[path].real if path in new_map else 0
        if before == after:
            continue
        changes.append(Growth(path=path, before=before, after=after))
    changes.sort(key=lambda g: g.delta, reverse=True)
    return changes


def rate_per_day(old: Survey, new: Survey) -> Optional[float]:
    """Net bytes gained per day between two surveys, from free space.

    Returns None when the surveys are too close together to divide by, rather
    than returning a huge number from a few seconds of noise.
    """
    elapsed = new.taken_at - old.taken_at
    if elapsed < 3600:
        return None
    days = elapsed / 86400.0
    return (old.free - new.free) / days
