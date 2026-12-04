"""A plan is a set of findings written to disk so a person can read it.

The gap between producing a plan and running it is the dangerous part. A
verdict is a measurement of a moment, and the moment passes. Deleting
Docker's VM data was correct in August and destructive in November, on
measured evidence both times; nothing about the stored verdict changed, the
disk did.

So a plan records when it was made, and `apply` revalidates before acting.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from . import __version__
from .types import NEVER, Finding

# A plan older than this is not acted on without a full re-proof.
DEFAULT_MAX_AGE = 3600.0


@dataclass
class Plan:
    created_at: float = field(default_factory=time.time)
    tool_version: str = __version__
    findings: List[Finding] = field(default_factory=list)
    note: str = ""

    def actionable(self) -> List[Finding]:
        return [f for f in self.findings if f.deletable]

    def refused(self) -> List[Finding]:
        return [f for f in self.findings if f.tier == NEVER or f.refusal]

    def reported_only(self) -> List[Finding]:
        return [
            f for f in self.findings
            if not f.deletable and f.tier != NEVER and not f.refusal
        ]

    def age(self, now: Optional[float] = None) -> float:
        return (time.time() if now is None else now) - self.created_at

    def is_stale(self, max_age: float = DEFAULT_MAX_AGE, now: Optional[float] = None) -> bool:
        return self.age(now) > max_age

    def estimated_bytes(self) -> int:
        """Upper bound, and labelled as such everywhere it is shown."""
        return sum(f.real_bytes for f in self.actionable())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "created_at": self.created_at,
            "tool_version": self.tool_version,
            "note": self.note,
            "findings": [f.to_dict() for f in self.findings],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Plan":
        return cls(
            created_at=float(data.get("created_at", 0.0)),
            tool_version=str(data.get("tool_version", "")),
            note=str(data.get("note", "")),
            findings=[Finding.from_dict(f) for f in data.get("findings") or []],
        )


def save(plan: Plan, path: str) -> str:
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w") as handle:
        json.dump(plan.to_dict(), handle, indent=1, sort_keys=True)
    return path


def load(path: str) -> Plan:
    with open(path, "r") as handle:
        return Plan.from_dict(json.load(handle))


def build(findings: Sequence[Finding], note: str = "") -> Plan:
    return Plan(findings=list(findings), note=note)


def select(
    plan: Plan,
    tiers: Optional[Sequence[str]] = None,
    finders: Optional[Sequence[str]] = None,
    paths: Optional[Sequence[str]] = None,
) -> Plan:
    """Narrow a plan. Selection never promotes anything into actionable.

    A finding with no warrant stays unusable no matter how it is filtered,
    which is the point: there is no combination of flags that turns a report
    into an authorization.
    """
    chosen = []  # type: List[Finding]
    for finding in plan.findings:
        if tiers and finding.tier not in tiers:
            continue
        if finders and finding.finder not in finders:
            continue
        if paths and not any(
            finding.path == p or finding.path.startswith(p.rstrip("/") + "/")
            for p in paths
        ):
            continue
        chosen.append(finding)
    return Plan(
        created_at=plan.created_at,
        tool_version=plan.tool_version,
        findings=chosen,
        note=plan.note,
    )
