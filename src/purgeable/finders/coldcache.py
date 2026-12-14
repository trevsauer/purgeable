"""Known-regenerable caches, scored by how long since anything touched them.

This is the only finder allowed to issue a SAFE warrant, and even then it
states what rebuilding costs. "Free" is not free if getting it back means a
3.5 GB download.

Honest limit, stated here and in the output: mtime records when a cache was
WRITTEN, not when it was last read. A model that is loaded daily but was
downloaded in April looks cold. macOS atime is unreliable enough that it
cannot settle the question either, so the finder reports the newest of mtime
and atime, names which one it used, and leaves anything it cannot age at
REVIEW rather than guessing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List, Optional, Tuple

from ..types import REVIEW, SAFE, Finding, human
from . import Context, finding_for, usage_for

NAME = "coldcache"


@dataclass
class CacheSpec:
    path: str
    label: str
    rebuild: str
    # True when each child should be reported separately. A model hub holds
    # independently downloaded items with independent ages, and collapsing
    # them into one entry hides that most are cold and one is not.
    per_child: bool = False


CACHES = (
    CacheSpec(
        "~/.cache/huggingface/hub",
        "HuggingFace model weights",
        "re-downloads from the HuggingFace hub",
        per_child=True,
    ),
    CacheSpec("~/.cache/torch", "torch hub downloads", "re-downloads on next use"),
    CacheSpec("~/.cache/whisper", "whisper model weights", "re-downloads on next use"),
    CacheSpec("~/.cache/puppeteer", "Puppeteer browsers", "re-downloads on next run"),
    CacheSpec("~/.cache/uv", "uv wheel cache", "re-downloads or rebuilds wheels"),
    CacheSpec("~/.cache/pip", "pip wheel cache", "re-downloads wheels"),
    CacheSpec("~/.cache/go-build", "Go build cache", "rebuilds on next compile"),
    CacheSpec("~/.cache/deno", "Deno module cache", "re-downloads modules"),
    CacheSpec("~/Library/Caches/pip", "pip wheel cache", "re-downloads wheels"),
    CacheSpec("~/Library/Caches/Homebrew", "Homebrew downloads", "re-downloads bottles"),
    CacheSpec(
        "~/Library/Caches/ms-playwright",
        "Playwright browsers",
        "re-downloads on next `playwright install`",
    ),
    CacheSpec("~/Library/Caches/deno", "Deno module cache", "re-downloads modules"),
    CacheSpec("~/Library/Caches/pnpm", "pnpm store", "re-downloads packages"),
    CacheSpec("~/Library/Caches/node-gyp", "node-gyp headers", "re-downloads headers"),
    CacheSpec("~/Library/Caches/Google", "Chrome cache", "rebuilds as you browse"),
    CacheSpec(
        "~/Library/Caches/com.spotify.client", "Spotify cache", "re-streams on demand"
    ),
    CacheSpec("~/Library/Caches/com.googlecode.iterm2", "iTerm2 cache", "rebuilds"),
    CacheSpec("~/Library/Caches/go-build", "Go build cache", "rebuilds on next compile"),
    CacheSpec(
        "~/Library/Developer/Xcode/DerivedData",
        "Xcode derived data",
        "rebuilds on next build, slowly",
    ),
    CacheSpec("~/.gradle/caches", "Gradle cache", "re-downloads dependencies"),
    CacheSpec("~/.cargo/registry/cache", "Cargo registry cache", "re-downloads crates"),
)


def find(context: Context) -> List[Finding]:
    findings = []  # type: List[Finding]
    roots = context.expanded_roots()
    for spec in CACHES:
        root = os.path.abspath(os.path.expanduser(spec.path))
        if not os.path.isdir(root):
            continue
        # This finder carries its own list of known locations, but it must
        # still honour --roots. Reporting every system cache when the user
        # asked about one project directory is a surprise, and in a test it
        # silently reaches the real machine.
        if not _under_any(root, roots):
            continue
        if spec.per_child:
            for child in _children(root):
                finding = _assess(child, spec, context)
                if finding is not None:
                    findings.append(finding)
        else:
            finding = _assess(root, spec, context)
            if finding is not None:
                findings.append(finding)
    return findings


def _under_any(path: str, roots: List[str]) -> bool:
    if not roots:
        return True
    for root in roots:
        if path == root or path.startswith(root.rstrip(os.sep) + os.sep):
            return True
    return False


def _children(root: str) -> List[str]:
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return []
    out = []  # type: List[str]
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                out.append(entry.path)
        except OSError:
            continue
    return out


def _assess(path: str, spec: CacheSpec, context: Context) -> Optional[Finding]:
    usage = usage_for(path, context)
    if usage.real < context.min_bytes:
        return None

    touched, source = _last_touched(path, usage)
    age = context.age_days(touched)

    evidence = {
        "cache": spec.label,
        "last_touched_source": source,
        "age_days": None if age is None else round(age, 1),
        "cold_days_threshold": context.cold_days,
        "files": usage.files,
        # Named so the reader can judge the verdict rather than trust it.
        "mtime_caveat": (
            "mtime records when this was written, not when it was last read"
        ),
    }

    if age is None:
        return finding_for(
            path,
            context,
            tier=REVIEW,
            warrant=None,
            evidence=evidence,
            rebuild_cost="%s (%s)" % (spec.rebuild, human(usage.real)),
            finder=NAME,
        )

    if age >= context.cold_days:
        return finding_for(
            path,
            context,
            tier=SAFE,
            warrant="regenerable_cache",
            evidence=evidence,
            rebuild_cost="%s (%s)" % (spec.rebuild, human(usage.real)),
            finder=NAME,
        )

    # Warm. Still worth naming -- it may be the largest thing on the disk --
    # but not something to delete out from under active work.
    evidence["why_not_safe"] = (
        "touched %.1f days ago, inside the %d-day threshold"
        % (age, context.cold_days)
    )
    return finding_for(
        path,
        context,
        tier=REVIEW,
        warrant=None,
        evidence=evidence,
        rebuild_cost="%s (%s)" % (spec.rebuild, human(usage.real)),
        finder=NAME,
    )


def _last_touched(path: str, usage) -> Tuple[Optional[float], str]:
    """Newest of the tree's mtime and the root's atime, and which one won."""
    newest_mtime = usage.newest_mtime
    try:
        atime = os.stat(path).st_atime
    except OSError:
        atime = None

    if newest_mtime is None and atime is None:
        return None, "unavailable"
    if atime is None:
        return newest_mtime, "mtime"
    if newest_mtime is None:
        return atime, "atime"
    if atime > newest_mtime:
        return atime, "atime"
    return newest_mtime, "mtime"
