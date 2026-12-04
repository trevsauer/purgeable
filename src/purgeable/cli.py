"""Command line interface.

Six commands, and one habit running through all of them: nothing destructive
happens without `--apply`, and `--apply` still cannot act on a finding that
carries no warrant.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional, Sequence

from . import __version__, ledger, plan as planmod, scan as scanmod
from .apply import PURGE, TRASH, StalePlan, apply_plan, empty_trash
from .finders import Context, run as run_finders
from .guard import Guard, load_never_globs
from .plan import DEFAULT_MAX_AGE, build, select
from .prove import prove
from .report import (
    capacity_line,
    findings_table,
    growth_table,
    rate_line,
    reclaim_line,
    staged_line,
    stamp,
    survey_table,
)
from .scan import DEFAULT_ROOTS
from .types import NEVER, REVIEW, SAFE, human
from .volume import Bracket, free_bytes


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="purgeable",
        description=(
            "Reclaim disk space, but only with proof. Every candidate carries "
            "the name of the check that authorized it and the evidence that "
            "check produced. Nothing without a warrant can be deleted."
        ),
        epilog="Dry run is the default everywhere. Add --apply to act.",
    )
    parser.add_argument("--version", action="version", version="purgeable " + __version__)
    sub = parser.add_subparsers(dest="command")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--roots",
        nargs="+",
        default=list(DEFAULT_ROOTS),
        help=(
            "where to look. The default spans /Library, /Applications, ~, "
            "/Users/Shared, /opt and /usr/local, because a scan of $HOME "
            "alone has missed hundreds of GB sitting outside it."
        ),
    )
    common.add_argument(
        "--min-bytes",
        type=_size,
        default=50 * 1024 * 1024,
        help="ignore anything smaller than this (default 50MB)",
    )

    p_scan = sub.add_parser("scan", parents=[common], help="rank what is on the volume")
    p_scan.add_argument("--depth", type=int, default=1)
    p_scan.add_argument("--limit", type=int, default=25)
    p_scan.add_argument("--save", action="store_true", help="record a survey for later comparison")
    p_scan.add_argument(
        "--since",
        metavar="SURVEY",
        nargs="?",
        const="auto",
        help="compare against a saved survey ('auto' picks the most recent)",
    )

    p_safe = sub.add_parser(
        "safe", parents=[common], help="regenerable caches only"
    )
    p_safe.add_argument("--cold-days", type=int, default=30)
    _add_action_flags(p_safe)

    p_suspects = sub.add_parser(
        "suspects", parents=[common], help="everything the finders can see"
    )
    p_suspects.add_argument("--cold-days", type=int, default=30)
    p_suspects.add_argument("--keep", type=int, default=1, help="versions to keep per family")
    p_suspects.add_argument("--min-family", type=int, default=3)
    p_suspects.add_argument("--evidence", action="store_true", help="print the full evidence")
    p_suspects.add_argument("--finder", nargs="+", help="limit to these finders")
    p_suspects.add_argument("--plan", metavar="FILE", help="write a plan file")

    p_prove = sub.add_parser("prove", help="compare two paths and print the verdict")
    p_prove.add_argument("a")
    p_prove.add_argument("b")

    p_apply = sub.add_parser("apply", help="execute a plan file")
    p_apply.add_argument("plan")
    p_apply.add_argument("--tier", nargs="+", choices=[SAFE, REVIEW, NEVER])
    p_apply.add_argument("--finder", nargs="+")
    p_apply.add_argument("--path", nargs="+", help="limit to these paths")
    p_apply.add_argument("--cold-days", type=int, default=30)
    p_apply.add_argument(
        "--revalidate",
        action="store_true",
        help="re-prove every warrant from the bytes; required for a stale plan",
    )
    p_apply.add_argument("--max-age", type=float, default=DEFAULT_MAX_AGE)
    _add_action_flags(p_apply)

    sub.add_parser("ledger", help="what was deleted, and what actually came back")

    p_empty = sub.add_parser("empty", help="empty the Trash and measure the reclaim")
    p_empty.add_argument("--confirm", action="store_true", help="required; this is not reversible")

    return parser


def _add_action_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually do it. Without this nothing is touched.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--trash",
        dest="mode",
        action="store_const",
        const=TRASH,
        help="move into ~/.Trash (default; reversible, frees nothing until emptied)",
    )
    mode.add_argument(
        "--purge",
        dest="mode",
        action="store_const",
        const=PURGE,
        help="delete outright",
    )
    parser.set_defaults(mode=TRASH)


def _size(text: str) -> int:
    """Accept 50MB, 2G, 1024 and so on."""
    units = {"K": 10 ** 3, "M": 10 ** 6, "G": 10 ** 9, "T": 10 ** 12}
    cleaned = text.strip().upper().rstrip("B")
    if cleaned and cleaned[-1] in units:
        return int(float(cleaned[:-1]) * units[cleaned[-1]])
    return int(float(cleaned))


def _context(args) -> Context:
    guard = Guard(never_globs=load_never_globs())
    return Context(
        roots=getattr(args, "roots", list(DEFAULT_ROOTS)),
        guard=guard,
        cold_days=getattr(args, "cold_days", 30),
        min_family=getattr(args, "min_family", 3),
        keep=getattr(args, "keep", 1),
        min_bytes=getattr(args, "min_bytes", 50 * 1024 * 1024),
    )


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_scan(args) -> int:
    survey = scanmod.scan(args.roots, depth=args.depth)
    print(survey_table(survey, limit=args.limit))

    if args.since:
        previous = (
            scanmod.latest() if args.since == "auto" else args.since
        )
        if not previous:
            print("\nno earlier survey to compare against. Run `purgeable scan --save` first.")
        else:
            old = scanmod.load(previous)
            print("\ncompared against %s (%s)" % (previous, stamp(old.taken_at)))
            print(growth_table(scanmod.diff(old, survey)))
            print("\n" + rate_line(scanmod.rate_per_day(old, survey)))

    if args.save:
        path = scanmod.save(survey)
        print("\nsurvey saved to %s" % path)
    return 0


def cmd_safe(args) -> int:
    context = _context(args)
    findings = run_finders(context, names=["coldcache"])
    safe_only = [f for f in findings if f.tier == SAFE and f.warrant]

    print(findings_table(findings))
    if not safe_only:
        print("\nnothing is safe to remove without your review.")
        return 0

    the_plan = build(safe_only, note="purgeable safe")
    return _execute(the_plan, context, args, estimated=the_plan.estimated_bytes())


def cmd_suspects(args) -> int:
    context = _context(args)
    findings = run_finders(context, names=args.finder)
    print(findings_table(findings, show_evidence=args.evidence))

    actionable = [f for f in findings if f.deletable]
    reported = [f for f in findings if not f.deletable and f.tier != NEVER]
    print(
        "\n%d of %d findings carry a warrant. The other %d are reported only "
        "and cannot be applied."
        % (len(actionable), len(findings), len(reported))
    )

    if args.plan:
        planmod.save(build(findings, note="purgeable suspects"), args.plan)
        print("plan written to %s" % args.plan)
        print("review it, then: purgeable apply %s --apply" % args.plan)
    return 0


def cmd_prove(args) -> int:
    verdict = prove(args.a, args.b)
    print(verdict.describe())
    if verdict.redundant:
        print("redundant side: %s" % verdict.redundant)
    if verdict.warrant:
        print("warrant: %s" % verdict.warrant)
    else:
        print("no warrant -- this comparison does not authorize a deletion")
    for key in sorted(verdict.evidence):
        print("  %s = %r" % (key, verdict.evidence[key]))
    return 0


def cmd_apply(args) -> int:
    context = _context(args)
    try:
        the_plan = planmod.load(args.plan)
    except (OSError, ValueError) as exc:
        print("cannot read %s: %s" % (args.plan, exc), file=sys.stderr)
        return 1

    narrowed = select(
        the_plan, tiers=args.tier, finders=args.finder, paths=args.path
    )
    return _execute(narrowed, context, args, estimated=narrowed.estimated_bytes())


def _execute(the_plan, context: Context, args, estimated: int) -> int:
    dry_run = not getattr(args, "apply", False)
    try:
        result = apply_plan(
            the_plan,
            context,
            mode=args.mode,
            dry_run=dry_run,
            revalidate=getattr(args, "revalidate", False),
            max_age=getattr(args, "max_age", DEFAULT_MAX_AGE),
        )
    except StalePlan as exc:
        print("refusing to run: %s" % exc, file=sys.stderr)
        return 1

    for outcome in result.outcomes:
        print("%-9s %s" % (outcome.action, outcome.path))
        if outcome.reason:
            print("          %s" % outcome.reason)

    if dry_run:
        print(
            "\ndry run. Nothing was touched. Up to %s could be reclaimed; add "
            "--apply to do it." % human(estimated)
        )
        return 0

    if result.staged_bytes:
        print("\n" + staged_line(len(result.acted()), result.staged_bytes))
    else:
        bracket = Bracket("/")
        bracket.before = 0
        bracket.after = result.measured_freed
        print("\n" + reclaim_line(estimated, bracket))
    return 0


def cmd_ledger(args) -> int:
    records = ledger.read_all()
    if not records:
        print("the ledger is empty. Nothing has been deleted by this tool.")
        return 0
    for record in records:
        print(
            "%s  %-8s %-10s %s"
            % (stamp(record.at), record.action, human(record.freed_bytes), record.path)
        )
        print("          warrant: %s (%s)" % (record.warrant, record.finder))
    print(
        "\n%d actions, %s actually reclaimed (measured, not estimated)."
        % (len(records), human(ledger.total_freed()))
    )
    return 0


def cmd_empty(args) -> int:
    if not args.confirm:
        print(
            "emptying the Trash is not reversible. Re-run with --confirm.",
            file=sys.stderr,
        )
        return 1
    result = empty_trash()
    bracket = Bracket("/")
    bracket.before = 0
    bracket.after = result.measured_freed
    print(
        "%d items removed. The volume gained %s."
        % (len(result.outcomes), human(result.measured_freed))
    )
    return 0


COMMANDS = {
    "scan": cmd_scan,
    "safe": cmd_safe,
    "suspects": cmd_suspects,
    "prove": cmd_prove,
    "apply": cmd_apply,
    "ledger": cmd_ledger,
    "empty": cmd_empty,
}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    handler = COMMANDS[args.command]
    try:
        return handler(args)
    except KeyboardInterrupt:
        print("\ninterrupted. Nothing further was touched.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
