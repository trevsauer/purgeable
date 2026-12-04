"""Core types shared by every layer of purgeable.

The central idea lives in `Finding.warrant`. A finding without a warrant is a
report, not a candidate for deletion, and `apply` has no flag that overrides
that. Every delete this tool performs can name the check that authorized it and
the measured evidence that check produced.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

# Tiers. SAFE is reserved for content that regenerates itself with no human
# judgment required -- caches, and only caches. Everything else that could
# plausibly be deleted is REVIEW, which means a person must look at the
# evidence. NEVER is a hard refusal with a printed reason.
SAFE = "SAFE"
REVIEW = "REVIEW"
NEVER = "NEVER"

TIERS = (SAFE, REVIEW, NEVER)


def config_dir() -> str:
    """Where the user's own rules live, e.g. the never-list."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "purgeable")


def state_dir() -> str:
    """Where snapshots and the ledger live.

    Deliberately not under ~/Library: a cleanup tool whose own records sit in a
    directory that cleanup tools target is a tool that loses its memory.
    """
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "purgeable")


@dataclass
class Finding:
    """One candidate, carrying the proof that justifies acting on it.

    apparent_bytes and real_bytes are both recorded because they disagree in
    two common cases, and each disagreement has misled a cleanup session:

      - A sparse file reports a huge st_size and a small block count. Docker's
        Docker.raw measured 926 GB apparent against 30 GB real.
      - Hardlinked content is reachable by many paths but occupies one set of
        blocks. Summing st_size over a tree double-counts it.

    real_bytes is the honest upper bound on what deleting this path could
    return. The actual number still comes from a df bracket at apply time,
    because another reference may keep the blocks alive.
    """

    path: str
    apparent_bytes: int = 0
    real_bytes: int = 0
    tier: str = REVIEW
    warrant: Optional[str] = None
    evidence: Dict[str, Any] = field(default_factory=dict)
    rebuild_cost: str = ""
    finder: str = ""
    # Set when a guard rule refuses the path outright.
    refusal: Optional[str] = None

    @property
    def deletable(self) -> bool:
        return self.warrant is not None and self.tier != NEVER and not self.refusal

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "apparent_bytes": self.apparent_bytes,
            "real_bytes": self.real_bytes,
            "tier": self.tier,
            "warrant": self.warrant,
            "evidence": self.evidence,
            "rebuild_cost": self.rebuild_cost,
            "finder": self.finder,
            "refusal": self.refusal,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Finding":
        return cls(
            path=d["path"],
            apparent_bytes=d.get("apparent_bytes", 0),
            real_bytes=d.get("real_bytes", 0),
            tier=d.get("tier", REVIEW),
            warrant=d.get("warrant"),
            evidence=d.get("evidence") or {},
            rebuild_cost=d.get("rebuild_cost", ""),
            finder=d.get("finder", ""),
            refusal=d.get("refusal"),
        )


def human(n: int) -> str:
    """Bytes as a short decimal string. Decimal, not binary, to match df -h."""
    if n < 0:
        return "-" + human(-n)
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    size = float(n)
    for unit in units:
        if size < 1000.0 or unit == units[-1]:
            if unit == "B":
                return "%d B" % int(size)
            if size < 10:
                return "%.2f %s" % (size, unit)
            if size < 100:
                return "%.1f %s" % (size, unit)
            return "%d %s" % (int(round(size)), unit)
        size /= 1000.0
    return "%d B" % n
