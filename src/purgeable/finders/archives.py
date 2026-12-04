"""Archives sitting next to their own extracted contents.

The win is small per item and the trap is large. Deciding this by counting
entries is wrong twice over: `unzip -l` counts directory entries, so a
complete extraction can read as 64 files short, and a folder that nests one
level deeper than the archive looks like a total mismatch.

So this finder does no counting. It hands both sides to the comparator and
reports the verdict, including which normalization produced it.
"""

from __future__ import annotations

import os
from typing import List, Optional

from ..prove import A_SUBSET, EQUAL, prove_archive_against_dir
from ..types import REVIEW, Finding
from . import Context, finding_for, usage_for

NAME = "archives"

ARCHIVE_EXTENSIONS = (".zip", ".tar", ".tgz", ".tar.gz", ".tar.bz2", ".tar.xz")

# Suffixes an extraction tool or a person adds to the folder.
FOLDER_SUFFIXES = ("", "_extracted", " extracted", "-extracted", " folder")


def find(context: Context) -> List[Finding]:
    findings = []  # type: List[Finding]
    for root in context.expanded_roots():
        findings.extend(_examine(root, context))
    return findings


def _examine(parent: str, context: Context) -> List[Finding]:
    if not os.path.isdir(parent):
        return []
    try:
        names = sorted(e.name for e in os.scandir(parent))
    except OSError:
        return []

    present = set(names)
    findings = []  # type: List[Finding]

    for name in names:
        stem = _archive_stem(name)
        if stem is None:
            continue
        archive = os.path.join(parent, name)
        if usage_for(archive, context).real < context.min_bytes:
            continue

        folder = _matching_folder(stem, present, parent)
        if folder is None:
            continue

        verdict = prove_archive_against_dir(archive, folder)
        evidence = {
            "extracted_to": folder,
            "verdict": verdict.result,
            "method": verdict.method,
            "strength": verdict.strength,
            "normalization": verdict.evidence.get("normalization"),
            "archive_entries": verdict.evidence.get("archive_entries"),
            "disk_files": verdict.evidence.get("disk_files"),
            "missing_count": verdict.evidence.get("missing_count"),
            "counting_caveat": (
                "entry counts are not compared; a zip listing includes "
                "directory entries and a folder may nest one level deeper"
            ),
        }

        if verdict.result in (EQUAL, A_SUBSET) and verdict.proven:
            findings.append(
                finding_for(
                    archive,
                    context,
                    tier=REVIEW,
                    warrant=verdict.warrant,
                    evidence=evidence,
                    rebuild_cost="none -- every entry was verified on disk",
                    finder=NAME,
                )
            )
        else:
            evidence["why_no_warrant"] = (
                "the extraction is incomplete, the bytes disagree, or the "
                "archive format stores no checksum to compare"
            )
            findings.append(
                finding_for(
                    archive,
                    context,
                    tier=REVIEW,
                    warrant=None,
                    evidence=evidence,
                    finder=NAME,
                )
            )
    return findings


def _archive_stem(name: str) -> Optional[str]:
    lowered = name.lower()
    for ext in sorted(ARCHIVE_EXTENSIONS, key=len, reverse=True):
        if lowered.endswith(ext):
            return name[: -len(ext)]
    return None


def _matching_folder(stem: str, present, parent: str) -> Optional[str]:
    for suffix in FOLDER_SUFFIXES:
        candidate = stem + suffix
        if candidate in present:
            full = os.path.join(parent, candidate)
            if os.path.isdir(full):
                return full
    return None
