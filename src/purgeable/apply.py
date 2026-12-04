"""Execute a plan. Dry run unless told otherwise, and revalidate first.

Three rules are enforced here and cannot be switched off.

A finding with no warrant is never acted on. There is no flag for it. If the
finders could not prove a path was safe, no amount of user insistence at this
layer makes it safe -- the right move is to go and produce the proof.

Every warrant is revalidated at apply time. A stored verdict is not a current
verdict: deleting Docker's VM data was correct in August and destructive in
November on measured evidence both times.

A Trash move reports zero bytes freed, because that is the truth. Moving a
directory into ~/.Trash on the same volume is a rename. The blocks come back
when the Trash is emptied and not one moment sooner.
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence

from . import ledger
from .finders import Context
from .plan import DEFAULT_MAX_AGE, Plan
from .prove import prove
from .types import NEVER, SAFE, Finding, human
from .volume import Bracket, free_bytes

TRASH = "trash"
PURGE = "purge"

TRASHED = "trashed"
PURGED = "purged"
SKIPPED = "skipped"
FAILED = "failed"
WOULD = "would"


@dataclass
class Outcome:
    path: str
    action: str
    reason: str = ""
    apparent_bytes: int = 0
    real_bytes: int = 0
    freed_bytes: int = 0
    destination: Optional[str] = None


@dataclass
class Result:
    outcomes: List[Outcome] = field(default_factory=list)
    measured_freed: int = 0
    staged_bytes: int = 0
    estimated_bytes: int = 0
    dry_run: bool = True

    def acted(self) -> List[Outcome]:
        return [o for o in self.outcomes if o.action in (TRASHED, PURGED)]

    def skipped(self) -> List[Outcome]:
        return [o for o in self.outcomes if o.action in (SKIPPED, FAILED)]


class StalePlan(Exception):
    """Raised rather than silently trusting an old verdict."""


def apply_plan(
    plan: Plan,
    context: Context,
    mode: str = TRASH,
    dry_run: bool = True,
    revalidate: bool = False,
    max_age: float = DEFAULT_MAX_AGE,
    ledger_dir: Optional[str] = None,
    now: Optional[float] = None,
    home: Optional[str] = None,
) -> Result:
    if plan.is_stale(max_age, now) and not revalidate:
        raise StalePlan(
            "this plan is %.0f minutes old. A verdict is a measurement of a "
            "moment: deleting Docker's VM data was correct in August and "
            "destructive in November, with nothing about the stored verdict "
            "changed. Re-run the finders, or pass revalidate to re-prove "
            "every warrant now." % (plan.age(now) / 60.0)
        )

    result = Result(dry_run=dry_run, estimated_bytes=plan.estimated_bytes())
    overall = Bracket("/")
    overall.before = free_bytes("/")

    # Taken from the guard rather than from $HOME, so the destination is an
    # explicit argument instead of ambient process state.
    trash_home = home or context.guard.home

    for finding in plan.findings:
        outcome = _apply_one(
            finding, context, mode, dry_run, revalidate, ledger_dir, now, trash_home
        )
        result.outcomes.append(outcome)
        if outcome.action == TRASHED:
            result.staged_bytes += outcome.real_bytes
        result.measured_freed += outcome.freed_bytes

    overall.after = free_bytes("/")
    if not dry_run:
        # Prefer the volume-wide delta: the per-item sum misses blocks that
        # only came back once the last reference disappeared.
        result.measured_freed = overall.freed
    return result


def _apply_one(
    finding: Finding,
    context: Context,
    mode: str,
    dry_run: bool,
    revalidate: bool,
    ledger_dir: Optional[str],
    now: Optional[float],
    home: Optional[str] = None,
) -> Outcome:
    base = Outcome(
        path=finding.path,
        action=SKIPPED,
        apparent_bytes=finding.apparent_bytes,
        real_bytes=finding.real_bytes,
    )

    if finding.refusal:
        base.reason = "refused: %s" % finding.refusal
        return base

    if finding.warrant is None:
        # The rule with no override. Stated in full because a user who hits
        # this needs to know there is no flag to look for.
        base.reason = (
            "no warrant. This finding was reported, not authorized. There is "
            "no option that applies it -- produce the proof instead."
        )
        return base

    problem = revalidate_finding(finding, context, deep=revalidate)
    if problem:
        base.reason = "revalidation failed: %s" % problem
        return base

    if dry_run:
        base.action = WOULD
        base.reason = "would %s (up to %s)" % (mode, human(finding.real_bytes))
        return base

    bracket = Bracket("/")
    try:
        with bracket:
            if mode == TRASH:
                destination = move_to_trash(finding.path, home=home)
                base.destination = destination
                base.action = TRASHED
            else:
                _remove(finding.path)
                base.action = PURGED
    except OSError as exc:
        base.action = FAILED
        base.reason = "%s: %s" % (type(exc).__name__, exc)
        return base

    # A Trash move is a rename. Report zero rather than the rename's noise.
    base.freed_bytes = 0 if base.action == TRASHED else bracket.freed
    base.reason = (
        "moved to the Trash; 0 bytes freed until it is emptied"
        if base.action == TRASHED
        else "deleted"
    )

    ledger.append(
        ledger.Record(
            at=time.time() if now is None else now,
            path=finding.path,
            action=base.action,
            mode=mode,
            warrant=finding.warrant,
            finder=finding.finder,
            tier=finding.tier,
            apparent_bytes=finding.apparent_bytes,
            real_bytes=finding.real_bytes,
            freed_bytes=base.freed_bytes,
            reason=base.reason,
            evidence=finding.evidence,
            restored_to=base.destination,
        ),
        directory=ledger_dir,
    )
    return base


# ---------------------------------------------------------------------------
# revalidation
# ---------------------------------------------------------------------------


def revalidate_finding(
    finding: Finding, context: Context, deep: bool = False
) -> Optional[str]:
    """Re-check a warrant against the disk as it is now.

    Returns None when the warrant still holds, otherwise the reason it does
    not. The light pass always runs. The deep pass re-proves comparisons from
    the bytes, which is what a stale plan needs.
    """
    if not os.path.lexists(finding.path):
        return "the path no longer exists"

    refusal = context.guard.check(finding.path)
    if refusal is not None:
        return str(refusal)

    warrant = finding.warrant

    if warrant == "superseded_version":
        keepers = finding.evidence.get("superseded_by") or []
        parent = os.path.dirname(finding.path)
        for name in keepers:
            if not os.path.exists(os.path.join(parent, name)):
                return (
                    "the version that supersedes this one (%s) is gone, so "
                    "deleting this would leave no copy" % name
                )
        return None

    if warrant == "regenerable_cache":
        age = context.age_days(_newest_mtime(finding.path))
        if age is None:
            return "cannot determine how recently this cache was touched"
        if age < context.cold_days:
            return (
                "touched %.1f days ago, inside the %d-day threshold -- "
                "something started using it again" % (age, context.cold_days)
            )
        return None

    if warrant in ("proven_identical", "proven_subset"):
        peer = (
            finding.evidence.get("compared_with")
            or finding.evidence.get("claimed_copy_of")
            or finding.evidence.get("extracted_to")
        )
        if not peer:
            return "the finding does not record what it was compared against"
        if not os.path.exists(peer):
            return "the other copy (%s) is gone; this may now be the only one" % peer
        if deep:
            verdict = prove(finding.path, peer)
            if not verdict.proven:
                return "re-proof was inconclusive: %s" % verdict.describe()
            if verdict.warrant is None:
                return "re-proof no longer supports deletion: %s" % verdict.describe()
        return None

    if warrant == "installer_whose_product_is_installed":
        installed = finding.evidence.get("installed_at")
        if not installed or not os.path.exists(installed):
            return (
                "the installed product is no longer at %s, so this installer "
                "may be the only copy" % installed
            )
        return None

    if warrant == "purgeable_data_snapshot":
        return "snapshot deletion is not performed by this tool"

    return "unrecognised warrant %r" % warrant


def _newest_mtime(path: str) -> Optional[float]:
    newest = None  # type: Optional[float]
    if os.path.isfile(path):
        try:
            return os.stat(path).st_mtime
        except OSError:
            return None
    for current, _dirs, files in os.walk(path):
        for name in files:
            try:
                mtime = os.lstat(os.path.join(current, name)).st_mtime
            except OSError:
                continue
            if newest is None or mtime > newest:
                newest = mtime
    return newest


# ---------------------------------------------------------------------------
# removal
# ---------------------------------------------------------------------------


def trash_dir(home: Optional[str] = None) -> str:
    return os.path.join(home or os.path.expanduser("~"), ".Trash")


def move_to_trash(path: str, home: Optional[str] = None) -> str:
    """Rename into ~/.Trash, never overwriting what is already there."""
    target_dir = trash_dir(home)
    os.makedirs(target_dir, exist_ok=True)

    base = os.path.basename(path.rstrip(os.sep))
    destination = os.path.join(target_dir, base)
    if os.path.lexists(destination):
        stem, ext = os.path.splitext(base)
        suffix = time.strftime("%Y%m%d-%H%M%S")
        destination = os.path.join(target_dir, "%s %s%s" % (stem, suffix, ext))
        counter = 2
        while os.path.lexists(destination):
            destination = os.path.join(
                target_dir, "%s %s-%d%s" % (stem, suffix, counter, ext)
            )
            counter += 1

    try:
        os.rename(path, destination)
    except OSError as exc:
        # EXDEV: the Trash is on another volume, so a rename cannot work and
        # a copy-then-delete would not be reversible in the same way.
        raise OSError(
            "cannot move %s into %s: %s. The Trash must be on the same volume "
            "for a staged, reversible move." % (path, target_dir, exc)
        )
    return destination


def _remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def empty_trash(home: Optional[str] = None) -> Result:
    """Actually reclaim the staged bytes, measured rather than estimated."""
    target_dir = trash_dir(home)
    result = Result(dry_run=False)
    if not os.path.isdir(target_dir):
        return result

    bracket = Bracket("/")
    with bracket:
        for name in os.listdir(target_dir):
            path = os.path.join(target_dir, name)
            try:
                _remove(path)
                result.outcomes.append(Outcome(path=path, action=PURGED))
            except OSError as exc:
                result.outcomes.append(
                    Outcome(path=path, action=FAILED, reason=str(exc))
                )
    result.measured_freed = bracket.freed
    return result
