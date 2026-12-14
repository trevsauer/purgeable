"""Command line interface.

Two surfaces, one engine.

Humans get numbered steps, bar charts, and a prompt before anything moves.
`purgeable walkthrough` is the front door and needs no flags.

Tools get `--json` on every command and documented exit codes. Progress goes
to stderr so stdout stays parseable, and no command ever waits for input it
cannot get.

One habit runs through all of it: nothing destructive happens without
`--apply`, and `--apply` still cannot act on a finding that has no warrant.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional, Sequence

from . import __version__, doctor, ledger, plan as planmod, scan as scanmod
from . import walkthrough as walkthrough_mod
from .apply import PURGE, TRASH, StalePlan, apply_plan, empty_trash
from .finders import Context, run as run_finders
from .guard import Guard, load_never_globs
from .plan import DEFAULT_MAX_AGE, build, select
from .progress import Progress
from .prove import prove
from .report import (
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

# Exit codes, documented so a script can branch on them.
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_REFUSED = 2
EXIT_INTERRUPTED = 130


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="purgeable",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Reclaim disk space on macOS, but only with proof.\n\n"
            "Every candidate carries a warrant: the name of a check that\n"
            "passed, plus the evidence it produced. A finding without a\n"
            "warrant is a report, not a candidate, and no flag overrides that."
        ),
        epilog=(
            "NEW HERE?\n"
            "  purgeable walkthrough        seven guided steps, start to finish\n"
            "  purgeable doctor             check the machine first\n"
            "\n"
            "DRIVING THIS FROM A SCRIPT OR AN AI TOOL?\n"
            "  Add --json to any command for machine-readable output.\n"
            "  Progress goes to stderr; results go to stdout.\n"
            "  Exit codes: 0 ok, 1 error, 2 refused, 130 interrupted.\n"
            "  See AGENTS.md in the repository for a ready-made recipe.\n"
            "\n"
            "Dry run is the default everywhere. Add --apply to act."
        ),
    )
    parser.add_argument(
        "--version", action="version", version="purgeable " + __version__
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--json",
        action="store_true",
        help="machine-readable output on stdout",
    )
    shared.add_argument(
        "--quiet",
        action="store_true",
        help="no progress output on stderr",
    )

    scoped = argparse.ArgumentParser(add_help=False, parents=[shared])
    scoped.add_argument(
        "--roots",
        nargs="+",
        default=list(DEFAULT_ROOTS),
        metavar="PATH",
        help=(
            "where to look. The default spans /Library, /Applications, ~, "
            "/Users/Shared, /opt and /usr/local, because scanning $HOME alone "
            "has missed hundreds of GB sitting outside it."
        ),
    )
    scoped.add_argument(
        "--min-bytes",
        type=_size,
        default=50 * 1024 * 1024,
        metavar="SIZE",
        help="ignore anything smaller (default 50MB; accepts 2G, 500MB, 1024)",
    )

    p_walk = sub.add_parser(
        "walkthrough",
        parents=[shared],
        help="guided, seven numbered steps (start here)",
    )
    p_walk.add_argument("--roots", nargs="+", default=list(DEFAULT_ROOTS), metavar="PATH")
    p_walk.add_argument("--min-bytes", type=_size, default=50 * 1024 * 1024, metavar="SIZE")
    p_walk.add_argument("--cold-days", type=int, default=30, metavar="N")
    p_walk.add_argument("--keep", type=int, default=1, metavar="N")
    p_walk.add_argument("--min-family", type=int, default=3, metavar="N")
    p_walk.add_argument("--plan", metavar="FILE", help="where to write the plan")
    p_walk.add_argument(
        "--assume-no",
        action="store_true",
        help="never prompt; print the command for each step instead",
    )

    sub.add_parser("doctor", parents=[shared], help="check the machine is ready")

    p_scan = sub.add_parser("scan", parents=[scoped], help="rank what is on the volume")
    p_scan.add_argument("--depth", type=int, default=1, metavar="N")
    p_scan.add_argument("--limit", type=int, default=25, metavar="N")
    p_scan.add_argument("--save", action="store_true", help="record a survey for later")
    p_scan.add_argument(
        "--since",
        metavar="SURVEY",
        nargs="?",
        const="auto",
        help="compare against a saved survey ('auto' picks the most recent)",
    )

    p_safe = sub.add_parser("safe", parents=[scoped], help="regenerable caches only")
    p_safe.add_argument("--cold-days", type=int, default=30, metavar="N")
    _add_action_flags(p_safe)

    p_suspects = sub.add_parser(
        "suspects", parents=[scoped], help="everything the finders can see"
    )
    p_suspects.add_argument("--cold-days", type=int, default=30, metavar="N")
    p_suspects.add_argument(
        "--keep", type=int, default=1, metavar="N", help="versions to keep per family"
    )
    p_suspects.add_argument("--min-family", type=int, default=3, metavar="N")
    p_suspects.add_argument("--evidence", action="store_true", help="print full evidence")
    p_suspects.add_argument(
        "--finder",
        nargs="+",
        metavar="NAME",
        choices=["coldcache", "sprawl", "archives", "dupes", "installers", "snapshots"],
        help="limit to these finders",
    )
    p_suspects.add_argument("--plan", metavar="FILE", help="write a plan file")

    p_prove = sub.add_parser(
        "prove", parents=[shared], help="compare two paths and print the verdict"
    )
    p_prove.add_argument("a", metavar="PATH_A")
    p_prove.add_argument("b", metavar="PATH_B")

    p_apply = sub.add_parser("apply", parents=[shared], help="execute a plan file")
    p_apply.add_argument("plan", metavar="PLAN")
    p_apply.add_argument("--tier", nargs="+", choices=[SAFE, REVIEW, NEVER])
    p_apply.add_argument("--finder", nargs="+", metavar="NAME")
    p_apply.add_argument("--path", nargs="+", metavar="PATH", help="limit to these paths")
    p_apply.add_argument("--cold-days", type=int, default=30, metavar="N")
    p_apply.add_argument(
        "--revalidate",
        action="store_true",
        help="re-prove every warrant from the bytes; required for a stale plan",
    )
    p_apply.add_argument("--max-age", type=float, default=DEFAULT_MAX_AGE, metavar="SECONDS")
    _add_action_flags(p_apply)

    sub.add_parser(
        "ledger", parents=[shared], help="what was deleted, and what came back"
    )

    p_empty = sub.add_parser(
        "empty", parents=[shared], help="empty the Trash and measure the reclaim"
    )
    p_empty.add_argument(
        "--confirm", action="store_true", help="required; this is not reversible"
    )

    return parser


def _add_action_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--apply", action="store_true", help="actually do it (default: dry run)"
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
        "--purge", dest="mode", action="store_const", const=PURGE, help="delete outright"
    )
    parser.set_defaults(mode=TRASH)


def _size(text: str) -> int:
    """Accept 50MB, 2G, 1.5G, 1024."""
    units = {"K": 10 ** 3, "M": 10 ** 6, "G": 10 ** 9, "T": 10 ** 12}
    cleaned = text.strip().upper().rstrip("B")
    if cleaned and cleaned[-1] in units:
        return int(float(cleaned[:-1]) * units[cleaned[-1]])
    return int(float(cleaned))


def _context(args) -> Context:
    return Context(
        roots=getattr(args, "roots", list(DEFAULT_ROOTS)),
        guard=Guard(never_globs=load_never_globs()),
        cold_days=getattr(args, "cold_days", 30),
        min_family=getattr(args, "min_family", 3),
        keep=getattr(args, "keep", 1),
        min_bytes=getattr(args, "min_bytes", 50 * 1024 * 1024),
    )


def _progress(args) -> Progress:
    return Progress(enabled=not getattr(args, "quiet", False))


def _emit(args, data: Dict[str, Any], text: str) -> None:
    """JSON to stdout, or the human rendering. Never both."""
    if getattr(args, "json", False):
        print(json.dumps(data, indent=1, sort_keys=True, default=str))
    else:
        print(text)


def _findings_json(findings) -> List[Dict[str, Any]]:
    return [f.to_dict() for f in findings]


def _next_steps(lines: Sequence[str]) -> str:
    """Every command ends by saying what to do next."""
    body = ["", "NEXT:"]
    body.extend("  " + line for line in lines)
    return "\n".join(body)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_walkthrough(args) -> int:
    interactive = False if args.assume_no else None
    return walkthrough_mod.run(
        _context(args), plan_path=args.plan, interactive=interactive
    )


def cmd_doctor(args) -> int:
    report = doctor.run_checks()
    _emit(args, report.to_dict(), doctor.format_report(report))
    return EXIT_OK if report.usable else EXIT_ERROR


def cmd_scan(args) -> int:
    progress = _progress(args)
    progress.step("measuring %d root(s); this takes a minute or two" % len(args.roots))
    survey = scanmod.scan(args.roots, depth=args.depth)
    progress.done("measured %d locations" % len(survey.entries))

    data = {"survey": survey.to_dict()}
    text = [survey_table(survey, limit=args.limit)]

    if args.since:
        previous = scanmod.latest() if args.since == "auto" else args.since
        if not previous:
            text.append("")
            text.append(
                "No earlier survey to compare against. "
                "Run `purgeable scan --save` now, then again later."
            )
            data["growth"] = None
        else:
            old = scanmod.load(previous)
            changes = scanmod.diff(old, survey)
            rate = scanmod.rate_per_day(old, survey)
            text.append("")
            text.append("Compared against %s (%s)" % (previous, stamp(old.taken_at)))
            text.append(growth_table(changes))
            text.append("")
            text.append(rate_line(rate))
            data["growth"] = {
                "compared_with": previous,
                "bytes_per_day": rate,
                "changes": [
                    {"path": c.path, "before": c.before, "after": c.after, "delta": c.delta}
                    for c in changes
                ],
            }

    if args.save:
        saved = scanmod.save(survey)
        data["survey_saved_to"] = saved
        text.append("")
        text.append("Survey saved to %s" % saved)

    text.append(
        _next_steps(
            [
                "purgeable safe                  clear caches that rebuild themselves",
                "purgeable suspects --plan p.json everything else, with evidence",
                "purgeable scan --since auto     (later) see exactly what grew",
            ]
        )
    )
    _emit(args, data, "\n".join(text))
    return EXIT_OK


def cmd_safe(args) -> int:
    context = _context(args)
    progress = _progress(args)
    progress.step("checking known cache locations")
    findings = run_finders(context, names=["coldcache"])
    progress.done("checked %d cache location(s)" % len(findings))

    safe_only = [f for f in findings if f.tier == SAFE and f.warrant]
    the_plan = build(safe_only, note="purgeable safe")
    dry_run = not args.apply

    text = [findings_table(findings)]
    data = {
        "findings": _findings_json(findings),
        "actionable": len(safe_only),
        "estimated_bytes": the_plan.estimated_bytes(),
        "dry_run": dry_run,
    }

    if not safe_only:
        text.append("")
        text.append("No cache is cold enough to clear without your review.")
        text.append(
            _next_steps(["purgeable suspects   look at everything else"])
        )
        _emit(args, data, "\n".join(text))
        return EXIT_OK

    code, outcome_text, outcome_data = _execute(
        the_plan, context, args, the_plan.estimated_bytes()
    )
    text.append(outcome_text)
    data.update(outcome_data)
    _emit(args, data, "\n".join(text))
    return code


def cmd_suspects(args) -> int:
    context = _context(args)
    progress = _progress(args)
    names = args.finder or [
        "coldcache", "sprawl", "archives", "dupes", "installers", "snapshots"
    ]
    progress.step("running %d finder(s): %s" % (len(names), ", ".join(names)))
    findings = run_finders(context, names=args.finder)
    progress.done("produced %d finding(s)" % len(findings))

    actionable = [f for f in findings if f.deletable]
    reported = [f for f in findings if not f.deletable and f.tier != NEVER]
    refused = [f for f in findings if f.tier == NEVER]

    text = [findings_table(findings, show_evidence=args.evidence)]
    text.append("")
    text.append(
        "%d carry a warrant. %d are reported only and cannot be applied. "
        "%d were refused outright."
        % (len(actionable), len(reported), len(refused))
    )

    data = {
        "findings": _findings_json(findings),
        "actionable": len(actionable),
        "reported_only": len(reported),
        "refused": len(refused),
        "estimated_bytes": sum(f.real_bytes for f in actionable),
    }

    steps = []
    if args.plan:
        planmod.save(build(findings, note="purgeable suspects"), args.plan)
        data["plan_written_to"] = args.plan
        text.append("")
        text.append("Plan written to %s" % args.plan)
        steps = [
            "open %s and delete any entry you want to keep" % args.plan,
            "purgeable apply %s            dry run" % args.plan,
            "purgeable apply %s --apply    move to the Trash" % args.plan,
        ]
    else:
        steps = [
            "purgeable suspects --plan p.json   write this out as a plan",
            "purgeable prove PATH_A PATH_B      check any pair yourself",
        ]
    text.append(_next_steps(steps))
    _emit(args, data, "\n".join(text))
    return EXIT_OK


def cmd_prove(args) -> int:
    for path in (args.a, args.b):
        if not os.path.exists(path):
            print("no such path: %s" % path, file=sys.stderr)
            return EXIT_ERROR

    verdict = prove(args.a, args.b)
    text = [
        "A: %s" % args.a,
        "B: %s" % args.b,
        "",
        verdict.describe(),
    ]
    if verdict.redundant:
        text.append("redundant side: %s" % verdict.redundant)
    if verdict.warrant:
        text.append("warrant: %s" % verdict.warrant)
    else:
        text.append("no warrant -- this comparison does not authorize a deletion")
    text.append("")
    text.append("EVIDENCE:")
    for key in sorted(verdict.evidence):
        text.append("  %s = %r" % (key, verdict.evidence[key]))

    data = {
        "a": args.a,
        "b": args.b,
        "result": verdict.result,
        "method": verdict.method,
        "strength": verdict.strength,
        "proven": verdict.proven,
        "warrant": verdict.warrant,
        "redundant": verdict.redundant,
        "evidence": verdict.evidence,
    }
    _emit(args, data, "\n".join(text))
    return EXIT_OK


def cmd_apply(args) -> int:
    context = _context(args)
    try:
        the_plan = planmod.load(args.plan)
    except (OSError, ValueError) as exc:
        print("cannot read %s: %s" % (args.plan, exc), file=sys.stderr)
        return EXIT_ERROR

    narrowed = select(the_plan, tiers=args.tier, finders=args.finder, paths=args.path)
    code, text, data = _execute(narrowed, context, args, narrowed.estimated_bytes())
    data["plan"] = args.plan
    _emit(args, data, text)
    return code


def _execute(the_plan, context: Context, args, estimated: int):
    """Shared by `safe` and `apply`. Returns (exit code, text, json data)."""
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
        return EXIT_REFUSED, "", {"refused": str(exc)}

    lines = [""]
    for outcome in result.outcomes:
        lines.append("  %-9s %s" % (outcome.action, outcome.path))
        if outcome.reason:
            lines.append("            %s" % outcome.reason)

    data = {
        "dry_run": dry_run,
        "mode": args.mode,
        "estimated_bytes": estimated,
        "measured_freed_bytes": result.measured_freed,
        "staged_bytes": result.staged_bytes,
        "outcomes": [
            {
                "path": o.path,
                "action": o.action,
                "reason": o.reason,
                "real_bytes": o.real_bytes,
                "freed_bytes": o.freed_bytes,
                "destination": o.destination,
            }
            for o in result.outcomes
        ],
    }

    if dry_run:
        lines.append("")
        lines.append(
            "Dry run. Nothing was touched. Up to %s could be reclaimed."
            % human(estimated)
        )
        lines.append(_next_steps(["re-run with --apply to move these to the Trash"]))
        return EXIT_OK, "\n".join(lines), data

    lines.append("")
    if result.staged_bytes:
        lines.append(staged_line(len(result.acted()), result.staged_bytes))
        lines.append(_next_steps(["purgeable empty --confirm    reclaim the space"]))
    else:
        lines.append(reclaim_line(estimated, _as_bracket(result.measured_freed)))
        lines.append(_next_steps(["purgeable ledger    see the record"]))
    return EXIT_OK, "\n".join(lines), data


def _as_bracket(freed: int):
    from .volume import Bracket

    bracket = Bracket("/")
    bracket.before = 0
    bracket.after = freed
    return bracket


def cmd_ledger(args) -> int:
    records = ledger.read_all()
    data = {
        "records": [
            {
                "at": r.at,
                "path": r.path,
                "action": r.action,
                "warrant": r.warrant,
                "finder": r.finder,
                "freed_bytes": r.freed_bytes,
                "real_bytes": r.real_bytes,
            }
            for r in records
        ],
        "total_freed_bytes": ledger.total_freed(),
    }
    if not records:
        _emit(
            args,
            data,
            "The ledger is empty. This tool has not deleted anything yet.",
        )
        return EXIT_OK

    lines = []
    for record in records:
        lines.append(
            "%s  %-8s %10s  %s"
            % (stamp(record.at), record.action, human(record.freed_bytes), record.path)
        )
        lines.append("            warrant: %s (%s)" % (record.warrant, record.finder))
    lines.append("")
    lines.append(
        "%d action(s), %s actually reclaimed -- measured from df, not estimated."
        % (len(records), human(ledger.total_freed()))
    )
    _emit(args, data, "\n".join(lines))
    return EXIT_OK


def cmd_empty(args) -> int:
    if not args.confirm:
        print(
            "Emptying the Trash cannot be undone. Re-run with --confirm.",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    result = empty_trash()
    data = {
        "items": len(result.outcomes),
        "measured_freed_bytes": result.measured_freed,
    }
    _emit(
        args,
        data,
        "%d item(s) removed. The volume gained %s."
        % (len(result.outcomes), human(result.measured_freed)),
    )
    return EXIT_OK


COMMANDS = {
    "walkthrough": cmd_walkthrough,
    "doctor": cmd_doctor,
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
        return EXIT_OK
    try:
        return COMMANDS[args.command](args)
    except KeyboardInterrupt:
        print("\nInterrupted. Nothing further was touched.", file=sys.stderr)
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
