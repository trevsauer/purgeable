"""Sibling directories where one tree's content is contained in another.

Scope, stated plainly because the gap matters: this is NOT a whole-volume
duplicate finder. Hashing every file on a 926 GB disk to find arbitrary
duplicate pairs costs hours and finds mostly noise. This finder generates
cheap candidates -- directories sharing a parent whose names are related, or
whose measured sizes match exactly -- and then proves or refutes each one.

Equal size is a reason to LOOK, never a reason to delete. Two folders at
exactly 782 MB each, one of them named BACKUP, held different tracklists.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from ..prove import A_SUBSET, B_SUBSET, DIFFERENT, EQUAL, prove_trees
from ..types import REVIEW, Finding
from . import Context, finding_for, usage_for

NAME = "dupes"


@dataclass
class Candidate:
    a: str
    b: str
    reason: str


def find(context: Context) -> List[Finding]:
    findings = []  # type: List[Finding]
    for root in context.expanded_roots():
        for parent in _parents(root):
            findings.extend(_examine(parent, context))
    return _dedupe(findings)


def _parents(root: str) -> List[str]:
    out = [root]
    try:
        for entry in sorted(os.scandir(root), key=lambda e: e.name):
            try:
                if entry.is_dir(follow_symlinks=False):
                    out.append(entry.path)
            except OSError:
                continue
    except OSError:
        pass
    return out


def _examine(parent: str, context: Context) -> List[Finding]:
    directories = _sized_directories(parent, context)
    if len(directories) < 2:
        return []

    findings = []  # type: List[Finding]
    for candidate in _candidates(directories):
        verdict = prove_trees(candidate.a, candidate.b)
        evidence = {
            "compared_with": candidate.b,
            "candidate_reason": candidate.reason,
            "verdict": verdict.result,
            "method": verdict.method,
            "strength": verdict.strength,
            "only_in_a_count": verdict.evidence.get("only_in_a_count"),
            "only_in_b_count": verdict.evidence.get("only_in_b_count"),
            "content_mismatch_count": verdict.evidence.get("content_mismatch_count"),
        }

        if verdict.result == DIFFERENT or not verdict.proven:
            evidence["lesson"] = (
                "the candidate looked like a duplicate and the bytes refute "
                "it. Neither side can be deleted."
            )
            findings.append(
                finding_for(
                    candidate.a,
                    context,
                    tier=REVIEW,
                    warrant=None,
                    evidence=evidence,
                    finder=NAME,
                )
            )
            continue

        if verdict.result == EQUAL:
            # Identical. Name the second one as the redundant copy, but say
            # that the choice of which to keep is arbitrary.
            evidence["note"] = (
                "both copies are identical; keeping the other one instead is "
                "equally correct"
            )
            redundant = candidate.b
        elif verdict.result == A_SUBSET:
            redundant = candidate.a
        else:
            redundant = candidate.b

        findings.append(
            finding_for(
                redundant,
                context,
                tier=REVIEW,
                warrant=verdict.warrant,
                evidence=evidence,
                rebuild_cost="none -- the content exists in the other copy",
                finder=NAME,
            )
        )
    return findings


def _sized_directories(parent: str, context: Context) -> List[Tuple[str, int]]:
    out = []  # type: List[Tuple[str, int]]
    try:
        entries = sorted(os.scandir(parent), key=lambda e: e.name)
    except OSError:
        return out
    for entry in entries:
        try:
            if not entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                continue
        except OSError:
            continue
        if entry.name.startswith("."):
            continue
        real = usage_for(entry.path, context).real
        if real >= context.min_bytes:
            out.append((entry.path, real))
    return out


def _candidates(directories: List[Tuple[str, int]]) -> List[Candidate]:
    candidates = []  # type: List[Candidate]
    seen = set()  # type: set

    by_size = {}  # type: Dict[int, List[str]]
    for path, real in directories:
        by_size.setdefault(real, []).append(path)

    # Identical measured size: a reason to look, not a verdict.
    for real, paths in by_size.items():
        if len(paths) < 2:
            continue
        for i in range(len(paths)):
            for j in range(i + 1, len(paths)):
                key = (paths[i], paths[j])
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(
                    Candidate(paths[i], paths[j], "identical measured size")
                )

    # Related names: one is a prefix of the other.
    names = [(path, os.path.basename(path)) for path, _ in directories]
    for i in range(len(names)):
        for j in range(len(names)):
            if i == j:
                continue
            path_a, name_a = names[i]
            path_b, name_b = names[j]
            if len(name_a) <= len(name_b):
                continue
            if not name_a.lower().startswith(name_b.lower()):
                continue
            key = (path_b, path_a)
            if key in seen or (path_a, path_b) in seen:
                continue
            seen.add(key)
            candidates.append(
                Candidate(path_b, path_a, "one name is a prefix of the other")
            )

    return candidates


def _dedupe(findings: List[Finding]) -> List[Finding]:
    out = []  # type: List[Finding]
    seen = set()  # type: set
    for finding in findings:
        key = (finding.path, finding.evidence.get("compared_with"))
        if key in seen:
            continue
        seen.add(key)
        out.append(finding)
    return out
