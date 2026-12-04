"""Finders propose candidates. Only a finder can issue a warrant.

Each finder is a module exposing `NAME` and `find(context) -> List[Finding]`.
A finder may return findings with no warrant; those are reports, and `apply`
will refuse to act on them. That is deliberate. Being able to say "this is
24 GB and I cannot prove it is safe" is more useful than silence, and far
more useful than a guess dressed as a recommendation.

Every finding is passed through the guard before it leaves `run()`, so a
finder cannot accidentally propose something the refusal layer forbids.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from ..guard import Guard
from ..types import NEVER, Finding
from ..volume import Usage, measure


@dataclass
class Context:
    """Everything a finder needs, with external lookups injectable."""

    roots: Sequence[str] = ()
    guard: Guard = field(default_factory=Guard)

    # A cache is only SAFE once nothing has touched it for this long.
    cold_days: int = 30
    # Version families: how many members before it counts as sprawl, and how
    # many of the newest to keep.
    min_family: int = 3
    keep: int = 1
    # Ignore anything smaller than this. Below it the risk outweighs the win.
    min_bytes: int = 50 * 1024 * 1024

    now: float = field(default_factory=time.time)
    home: str = field(default_factory=lambda: os.path.expanduser("~"))

    # Injected for tests.
    snapshot_runner: Optional[Callable[[List[str]], Optional[str]]] = None
    device_runner: Optional[Callable[[List[str]], Optional[str]]] = None

    # Shared across every finder in one run so hardlinked content is measured
    # once, exactly as in scan().
    seen: Set[Tuple[int, int]] = field(default_factory=set)

    def age_days(self, mtime: Optional[float]) -> Optional[float]:
        if mtime is None:
            return None
        return (self.now - mtime) / 86400.0

    def expanded_roots(self) -> List[str]:
        out = []  # type: List[str]
        for root in self.roots:
            path = os.path.abspath(os.path.expanduser(root))
            if os.path.exists(path):
                out.append(path)
        return out


def usage_for(path: str, context: Context) -> Usage:
    """Measure without the shared `seen` set.

    Findings are alternatives to one another, not a partition of the disk. If
    two findings name overlapping content, each still needs its own honest
    size, so sharing `seen` here would zero out the second one.
    """
    return measure(path, seen=set())


def finding_for(path: str, context: Context, **kwargs) -> Finding:
    """Build a Finding with its sizes measured and the guard already applied."""
    usage = usage_for(path, context)
    finding = Finding(
        path=path,
        apparent_bytes=usage.apparent,
        real_bytes=usage.real,
        **kwargs
    )
    refusal = context.guard.check(path)
    if refusal is not None:
        finding.refusal = str(refusal)
        finding.tier = NEVER
        finding.warrant = None
    return finding


def all_finders():
    from . import archives, coldcache, dupes, installers, snapshots, sprawl

    return [coldcache, sprawl, archives, dupes, installers, snapshots]


def run(context: Context, names: Optional[Sequence[str]] = None) -> List[Finding]:
    """Run every finder, or the named subset, and return their findings.

    A finder that raises does not take the run down with it. A disk scan
    touches millions of paths across filesystems with inconsistent
    permissions, and losing five working finders to one unexpected OSError
    would be the wrong trade.
    """
    findings = []  # type: List[Finding]
    for module in all_finders():
        if names and module.NAME not in names:
            continue
        try:
            found = module.find(context)
        except Exception as exc:  # noqa: BLE001 - see docstring
            findings.append(
                Finding(
                    path="(finder: %s)" % module.NAME,
                    tier=NEVER,
                    finder=module.NAME,
                    refusal="finder_failed: %s: %s" % (type(exc).__name__, exc),
                )
            )
            continue
        for finding in found:
            finding.finder = finding.finder or module.NAME
        findings.extend(found)
    return findings
