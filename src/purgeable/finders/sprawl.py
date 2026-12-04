"""Version sprawl: families of near-copies that accumulate one save at a time.

This is the finder no other cleanup tool has, and on the machine this project
came from it accounted for roughly 40 of the 45 GB recovered by hand:

    62 files named hesback-v8 .. hesback-v30     16 GB
    27 directories named stems_NP-FRESH-128-v1 ..  24 GB

No single item looks like a problem. A treemap shows 27 similar boxes and
leaves you to notice. A cache cleaner never looks at them at all.

Two rules keep this honest.

Sprawl findings are ALWAYS review tier. These are renders, mixes, exports --
the user's own work. The finder can show that v1 through v29 are superseded
by v30; it cannot know that v17 is the one the client approved.

A name that merely claims to be a copy is not evidence. `-BACKUP`, `copy`,
` 2`, `old` and `final` are treated as candidates for comparison, never as
verdicts: the finder runs the comparator against the base and reports what
the bytes say. A folder named `04-masters-concept1-BACKUP` with exactly the
same byte total as `04-masters` held a different tracklist in a different
running order.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from ..prove import A_SUBSET, B_SUBSET, DIFFERENT, EQUAL, prove
from ..types import REVIEW, Finding, human
from . import Context, finding_for, usage_for

NAME = "sprawl"

# A trailing version token: "-v30", "_v7", " v2", and the "-v30-barlock" form
# where a word follows the number.
_VERSIONED = re.compile(
    r"^(?P<stem>.*?)[-_. ]v(?P<num>\d+)(?P<rest>[-_. ].*)?$", re.IGNORECASE
)
# A bare trailing number: "render-3", "take 12".
_NUMBERED = re.compile(r"^(?P<stem>.*?)[-_. ](?P<num>\d+)$")

# Suffixes that CLAIM to be a copy. Each one gets compared, never trusted.
_COPY_SUFFIXES = (
    "backup",
    "bak",
    "copy",
    "old",
    "final",
    "orig",
    "original",
    "2",
    "3",
)
_COPY_PATTERN = re.compile(
    r"^(?P<stem>.*?)[-_. ]\(?(?P<tag>%s)\)?$" % "|".join(_COPY_SUFFIXES),
    re.IGNORECASE,
)


@dataclass
class Member:
    path: str
    name: str
    version: Optional[int]
    mtime: float
    real: int


@dataclass
class Family:
    stem: str
    ext: str
    parent: str
    members: List[Member] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(m.real for m in self.members)

    def ordered(self) -> List[Member]:
        """Newest first: by version number when parseable, else by mtime."""
        return sorted(
            self.members,
            key=lambda m: (m.version if m.version is not None else -1, m.mtime),
            reverse=True,
        )


def find(context: Context) -> List[Finding]:
    """Both passes: numbered version families, and names that claim a copy."""
    findings = []  # type: List[Finding]
    for root in context.expanded_roots():
        for parent in _parents_to_examine(root):
            findings.extend(_examine(parent, context))
    findings.extend(find_claimed_copies(context))
    return findings


def _parents_to_examine(root: str) -> List[str]:
    """`root` itself plus its immediate subdirectories.

    Sprawl collects inside one directory, so there is no need to recurse the
    whole tree. Scanning a level down catches the common case of a project
    directory holding an `output/` or `renders/` folder.
    """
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
    families = _group(parent, context)
    findings = []  # type: List[Finding]
    for family in families:
        if len(family.members) < context.min_family:
            continue
        if family.total < context.min_bytes:
            continue
        findings.extend(_propose(family, context))
    return findings


def _group(parent: str, context: Context) -> List[Family]:
    try:
        entries = list(os.scandir(parent))
    except OSError:
        return []

    groups = {}  # type: Dict[Tuple[str, str, str], Family]
    for entry in entries:
        try:
            if entry.is_symlink():
                continue
            stat = entry.stat(follow_symlinks=False)
        except OSError:
            continue

        name = entry.name
        if name.startswith("."):
            continue

        base, ext = _split_ext(name, entry)
        parsed = _parse_version(base)
        if parsed is None:
            continue
        stem, version = parsed
        if not stem:
            continue

        usage = usage_for(entry.path, context)
        key = (parent, stem, ext)
        family = groups.get(key)
        if family is None:
            family = Family(stem=stem, ext=ext, parent=parent)
            groups[key] = family
        family.members.append(
            Member(
                path=entry.path,
                name=name,
                version=version,
                mtime=stat.st_mtime,
                real=usage.real,
            )
        )
    return list(groups.values())


def _split_ext(name: str, entry) -> Tuple[str, str]:
    try:
        if entry.is_dir(follow_symlinks=False):
            return name, ""
    except OSError:
        return name, ""
    base, ext = os.path.splitext(name)
    return base, ext.lower()


def _parse_version(base: str) -> Optional[Tuple[str, Optional[int]]]:
    match = _VERSIONED.match(base)
    if match:
        return match.group("stem"), int(match.group("num"))
    match = _NUMBERED.match(base)
    if match:
        return match.group("stem"), int(match.group("num"))
    return None


def _propose(family: Family, context: Context) -> List[Finding]:
    ordered = family.ordered()
    keepers = ordered[: max(1, context.keep)]
    superseded = ordered[max(1, context.keep) :]
    if not superseded:
        return []

    keeper_names = [m.name for m in keepers]
    findings = []  # type: List[Finding]
    for member in superseded:
        evidence = {
            "family_stem": family.stem,
            "family_extension": family.ext or "(directory)",
            "family_size": len(ordered),
            "family_total": family.total,
            "version": member.version,
            "superseded_by": keeper_names,
            "newest_version": keepers[0].version,
            "why_review": (
                "these are your own renders or exports. The finder can show "
                "that this one is superseded; it cannot know whether it is "
                "the version someone approved."
            ),
        }
        findings.append(
            finding_for(
                member.path,
                context,
                tier=REVIEW,
                warrant="superseded_version",
                evidence=evidence,
                rebuild_cost="re-render from the project, if the project still exists",
                finder=NAME,
            )
        )
    return findings


# ---------------------------------------------------------------------------
# copy-suffix names, compared rather than believed
# ---------------------------------------------------------------------------


def find_claimed_copies(context: Context) -> List[Finding]:
    """Paths whose NAME says "copy" -- each compared against its base.

    Kept separate from the version-family pass because the output is a
    verdict, not a ranking, and because the interesting result is usually a
    refutation: the name said backup and the bytes said otherwise.
    """
    findings = []  # type: List[Finding]
    for root in context.expanded_roots():
        for parent in _parents_to_examine(root):
            findings.extend(_compare_claimed_copies(parent, context))
    return findings


def _compare_claimed_copies(parent: str, context: Context) -> List[Finding]:
    try:
        names = sorted(e.name for e in os.scandir(parent))
    except OSError:
        return []
    present = set(names)
    findings = []  # type: List[Finding]

    for name in names:
        if name.startswith("."):
            continue
        base, ext = os.path.splitext(name)
        match = _COPY_PATTERN.match(base)
        if not match:
            continue
        original = match.group("stem") + ext
        if original not in present or original == name:
            continue

        claimed = os.path.join(parent, name)
        source = os.path.join(parent, original)
        if usage_for(claimed, context).real < context.min_bytes:
            continue

        verdict = prove(claimed, source)
        evidence = {
            "claimed_copy_of": source,
            "name_suffix": match.group("tag"),
            "verdict": verdict.result,
            "method": verdict.method,
            "strength": verdict.strength,
            "detail": verdict.evidence,
        }

        if verdict.result == DIFFERENT or not verdict.proven:
            evidence["lesson"] = (
                "the name claims a copy and the comparison refutes it. Equal "
                "size is not equal content."
            )
            findings.append(
                finding_for(
                    claimed,
                    context,
                    tier=REVIEW,
                    warrant=None,
                    evidence=evidence,
                    finder=NAME,
                )
            )
            continue

        # Proven identical, or proven to be contained in the original.
        redundant = verdict.redundant or claimed
        if verdict.result == EQUAL:
            redundant = claimed
        elif verdict.result == A_SUBSET:
            redundant = claimed
        elif verdict.result == B_SUBSET:
            redundant = source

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
