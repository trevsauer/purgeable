"""Terminal output.

Pure functions returning strings, so the tests can assert on what a user
actually sees. Two presentation rules carry real weight:

  - `apparent` and `real` are always shown together when they disagree. A
    single number has to be either the naive sum or the block count, and each
    one is wrong in a different direction.
  - A claimed reclaim is never printed without the measured one beside it.
"""

from __future__ import annotations

import time
from typing import Dict, Iterable, List, Optional, Sequence

from .scan import Growth, Survey
from .types import NEVER, REVIEW, SAFE, Finding, human
from .volume import Bracket


def capacity_line(survey: Survey) -> str:
    used = survey.total - survey.free
    pct = (100.0 * used / survey.total) if survey.total else 0.0
    line = "%s free of %s (%.0f%% used)" % (
        human(survey.free),
        human(survey.total),
        pct,
    )
    if pct >= 99.0:
        line += "  -- the volume is full enough to break tools that need scratch space"
    elif pct >= 95.0:
        line += "  -- running low"
    return line


def bar(value: int, largest: int, width: int = 16) -> str:
    """A proportional bar, drawn in ASCII so it survives any terminal.

    Scaled against the largest row rather than the volume, because the
    question a ranking answers is "which of these is big", not "how full is
    the disk". capacity_line() answers the second one.
    """
    if largest <= 0 or value <= 0:
        return " " * width
    filled = int(round(width * float(value) / float(largest)))
    filled = max(1, min(width, filled))
    return ("#" * filled) + ("." * (width - filled))


def survey_table(survey: Survey, limit: int = 25) -> str:
    rows = survey.ranked(limit)
    if not rows:
        return "nothing measured"

    width = max(len(r.path) for r in rows)
    width = min(width, 58)
    largest = rows[0].real
    out = [capacity_line(survey), ""]
    out.append("%-*s  %10s  %-16s  %s" % (width, "PATH", "SIZE", "SHARE", "NOTE"))
    out.append("-" * (width + 32))
    for row in rows:
        out.append(
            "%-*s  %10s  %-16s  %s"
            % (
                width,
                _clip(row.path, width),
                human(row.real),
                bar(row.real, largest),
                _note(row),
            )
        )
    total = sum(r.real for r in survey.entries)
    shown = sum(r.real for r in rows)
    out.append("")
    out.append(
        "showing the largest %d of %d locations: %s of %s measured"
        % (len(rows), len(survey.entries), human(shown), human(total))
    )
    return "\n".join(out)


def _note(row) -> str:
    notes = []
    if row.sparse:
        # Without this the reader cannot tell why a 926 GB file freed 30 GB.
        notes.append(
            "%d sparse (claims %s)" % (row.sparse, human(row.apparent))
        )
    if row.multilinked:
        notes.append(
            "%d hardlinked elsewhere -- deleting this alone frees less"
            % row.multilinked
        )
    return "; ".join(notes)


def growth_table(changes: Sequence[Growth], limit: int = 20) -> str:
    if not changes:
        return "no change between the two surveys"
    grew = [c for c in changes if c.delta > 0][:limit]
    shrank = [c for c in changes if c.delta < 0][-limit:]

    out = []  # type: List[str]
    if grew:
        out.append("GREW")
        for change in grew:
            label = "  +%s  %s" % (human(change.delta), change.path)
            if change.is_new:
                label += "  (new)"
            out.append(label)
    if shrank:
        out.append("")
        out.append("SHRANK")
        for change in sorted(shrank, key=lambda c: c.delta):
            label = "  %s  %s" % (human(change.delta), change.path)
            if change.is_gone:
                label += "  (gone)"
            out.append(label)
    return "\n".join(out)


def rate_line(bytes_per_day: Optional[float]) -> str:
    if bytes_per_day is None:
        return "the two surveys are less than an hour apart; no rate to report"
    direction = "lost" if bytes_per_day > 0 else "gained"
    return "free space %s about %s per day between the two surveys" % (
        direction,
        human(int(abs(bytes_per_day))),
    )


def findings_table(findings: Sequence[Finding], show_evidence: bool = False) -> str:
    if not findings:
        return "no candidates found"

    by_tier = {SAFE: [], REVIEW: [], NEVER: []}  # type: Dict[str, List[Finding]]
    for finding in findings:
        by_tier.setdefault(finding.tier, []).append(finding)

    out = []  # type: List[str]
    for tier in (SAFE, REVIEW, NEVER):
        group = sorted(by_tier.get(tier, []), key=lambda f: f.real_bytes, reverse=True)
        if not group:
            continue
        total = sum(f.real_bytes for f in group)
        out.append("%s  (%d items, up to %s)" % (tier, len(group), human(total)))
        out.append(_tier_caption(tier))
        for finding in group:
            out.append("  %10s  %s" % (human(finding.real_bytes), finding.path))
            if finding.refusal:
                out.append("              refused: %s" % finding.refusal)
            elif finding.warrant:
                out.append(
                    "              warrant: %s (%s)"
                    % (finding.warrant, finding.finder)
                )
            else:
                out.append(
                    "              no warrant -- reported only, cannot be applied"
                )
            if finding.rebuild_cost:
                out.append("              cost to rebuild: %s" % finding.rebuild_cost)
            if show_evidence and finding.evidence:
                for key in sorted(finding.evidence):
                    out.append("              %s = %r" % (key, finding.evidence[key]))
        out.append("")
    return "\n".join(out).rstrip()


def _tier_caption(tier: str) -> str:
    if tier == SAFE:
        return "  regenerates itself. The cost is a re-download, not lost work."
    if tier == REVIEW:
        return "  read the evidence before agreeing. This is your data."
    return "  refused. Listed so you can see it was considered and why."


def reclaim_line(claimed: int, bracket: Bracket) -> str:
    """Always print the measured number next to the claimed one."""
    lines = [
        "estimated up to %s; the volume actually gained %s"
        % (human(claimed), human(bracket.freed))
    ]
    divergence = bracket.divergence(claimed)
    if divergence:
        lines.append("  note: " + divergence)
    return "\n".join(lines)


def staged_line(count: int, staged_bytes: int) -> str:
    """A Trash move frees nothing. Say so rather than claiming a win."""
    return (
        "%d items (%s) moved to the Trash. The volume gained 0 bytes -- a Trash "
        "move is a rename, not a delete. Run `purgeable empty --confirm` to "
        "reclaim the space, or restore from the Trash to undo."
        % (count, human(staged_bytes))
    )


def stamp(when: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(when))


def _clip(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return "..." + text[-(width - 3) :]
