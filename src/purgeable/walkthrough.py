"""A guided, numbered pass from "my disk is full" to "space came back".

Two audiences, one code path.

A person at a terminal gets seven numbered steps. Each one says what it is
about to do, does the read-only part, shows the result, and asks before
anything is touched.

An AI tool, a script, or a CI job gets the same seven steps printed as an
explicit runbook with the exact command for each, and the walkthrough stops
before the first destructive step. Interactivity is detected from stdin, not
assumed, and never from /dev/tty -- /dev/tty can stay readable when a program
is being driven by another program, so a prompt keyed on it hangs forever.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from . import doctor, plan as planmod, scan as scanmod
from .apply import TRASH, apply_plan, empty_trash
from .finders import Context, run as run_finders
from .progress import Progress
from .report import (
    capacity_line,
    findings_table,
    reclaim_line,
    staged_line,
    survey_table,
)
from .types import NEVER, REVIEW, SAFE, human
from .volume import Bracket

TOTAL_STEPS = 7

DIVIDER = "-" * 72


@dataclass
class Session:
    """State carried between steps, so each one can explain the last."""

    context: Context
    plan_path: str
    interactive: bool
    out: object = field(default=None)
    # Injected so a caller -- or a test -- can silence it. The walkthrough
    # used to build its own and wrote to the real stderr regardless.
    progress: Progress = field(default_factory=Progress)
    survey: object = field(default=None)
    findings: List[object] = field(default_factory=list)
    staged: int = 0

    def say(self, text: str = "") -> None:
        print(text, file=self.out or sys.stdout)


def is_interactive(stream=None) -> bool:
    """True only when a human can actually answer a prompt.

    Keyed on stdin. A tool driving this through a pipe gets False and is
    handed a runbook instead of a question it cannot answer.
    """
    target = stream if stream is not None else sys.stdin
    try:
        return bool(target.isatty())
    except (AttributeError, ValueError):
        return False


def _header(session: Session, number: int, title: str, why: str) -> None:
    session.say()
    session.say(DIVIDER)
    session.say("STEP %d of %d   %s" % (number, TOTAL_STEPS, title))
    session.say(DIVIDER)
    for line in doctor._wrap(why, 72):
        session.say(line)
    session.say()


def _ask(session: Session, question: str, command: str) -> bool:
    """Consent, or the command to run instead.

    Default is no. A walkthrough that deletes when someone presses Return
    without reading is not a walkthrough.
    """
    if not session.interactive:
        session.say("NOT INTERACTIVE -- stopping here rather than guessing.")
        session.say("To continue, run:")
        session.say()
        session.say("    %s" % command)
        session.say()
        return False
    session.say()
    try:
        answer = input("%s [y/N] " % question)
    except (EOFError, KeyboardInterrupt):
        session.say()
        return False
    return answer.strip().lower() in ("y", "yes")


# ---------------------------------------------------------------------------
# the steps
# ---------------------------------------------------------------------------


def step_doctor(session: Session) -> bool:
    _header(
        session,
        1,
        "Check the machine",
        "Before measuring anything, confirm the tool can see the whole disk. "
        "Without Full Disk Access a scan silently reports less than you have, "
        "and a quiet undercount is worse than a refusal.",
    )
    report = doctor.run_checks()
    session.say(doctor.format_report(report))
    if not report.usable:
        session.say()
        session.say("Fix the failures above, then run `purgeable walkthrough` again.")
        return False
    return True


def step_scan(session: Session) -> bool:
    _header(
        session,
        2,
        "Find where the space went",
        "This ranks the volume, not just your home folder. A scan of $HOME "
        "alone has missed hundreds of gigabytes sitting in /Library and "
        "/Applications, three separate times. Large directories are not "
        "problems by themselves -- this step only tells you where to look.",
    )
    progress = session.progress
    progress.step("measuring the volume; this takes a minute or two")
    session.survey = scanmod.scan(session.context.roots, depth=1)
    progress.done("measured %d locations" % len(session.survey.entries))

    session.say(survey_table(session.survey, limit=15))
    saved = scanmod.save(session.survey)
    session.say()
    session.say("Survey saved to %s" % saved)
    session.say(
        "Run `purgeable scan --since auto` in a week to see exactly which "
        "directory grew."
    )
    return True


def step_safe(session: Session) -> bool:
    _header(
        session,
        3,
        "Caches that rebuild themselves",
        "These are the only findings the tool calls SAFE. Each one states what "
        "recovering it costs, because free is not free if it means a 3 GB "
        "download. Nothing here is your work.",
    )
    progress = session.progress
    progress.step("checking known cache locations")
    findings = run_finders(session.context, names=["coldcache"])
    progress.done("checked %d cache locations" % len(findings))

    session.say(findings_table(findings))
    safe = [f for f in findings if f.tier == SAFE and f.warrant]
    if not safe:
        session.say()
        session.say("No cache is cold enough to clear without your review. Moving on.")
        return True

    total = sum(f.real_bytes for f in safe)
    session.say()
    session.say(
        "%d cache(s) are cold and regenerable, up to %s." % (len(safe), human(total))
    )
    if not _ask(
        session,
        "Move these %d cache(s) to the Trash now?" % len(safe),
        "purgeable safe --apply",
    ):
        return True

    result = apply_plan(
        planmod.build(safe, note="walkthrough: safe"),
        session.context,
        mode=TRASH,
        dry_run=False,
    )
    session.staged += result.staged_bytes
    session.say()
    session.say(staged_line(len(result.acted()), result.staged_bytes))
    return True


def step_suspects(session: Session) -> bool:
    _header(
        session,
        4,
        "Everything else the tool can see",
        "This is your own data, so every finding is REVIEW and you decide. "
        "The tool shows which check authorized each one and the evidence it "
        "produced. Findings with no warrant are listed too -- they are "
        "reports, and no option will apply them.",
    )
    progress = session.progress
    progress.step("running six finders: caches, version families, archives, "
                  "duplicates, installers, snapshots")
    session.findings = run_finders(session.context)
    progress.done("produced %d findings" % len(session.findings))

    session.say(findings_table(session.findings))

    actionable = [f for f in session.findings if f.deletable]
    reported = [
        f for f in session.findings if not f.deletable and f.tier != NEVER
    ]
    refused = [f for f in session.findings if f.tier == NEVER]
    session.say()
    session.say(
        "%d carry a warrant. %d are reported only. %d were refused outright."
        % (len(actionable), len(reported), len(refused))
    )
    return True


def step_plan(session: Session) -> bool:
    _header(
        session,
        5,
        "Write a plan you can read",
        "The plan is plain JSON, one entry per finding, each with its warrant "
        "and evidence. Open it, delete any entry you want to keep, and save "
        "it. Nothing is acted on until you run apply.",
    )
    planmod.save(
        planmod.build(session.findings, note="walkthrough"), session.plan_path
    )
    actionable = [f for f in session.findings if f.deletable]
    session.say("Plan written to %s" % session.plan_path)
    session.say()
    session.say("How to read an entry:")
    session.say('  "warrant"  the check that authorized it. null means it cannot be applied.')
    session.say('  "evidence" the measurements that check produced.')
    session.say('  "tier"     SAFE regenerates itself. REVIEW is your data. NEVER is refused.')
    session.say('  "real_bytes" an upper bound. The measured reclaim comes from df at apply time.')
    session.say()
    session.say(
        "It holds %d actionable entr(ies), up to %s."
        % (len(actionable), human(sum(f.real_bytes for f in actionable)))
    )
    session.say()
    session.say("Narrow it before applying if you want, for example:")
    session.say("    purgeable apply %s --finder sprawl" % session.plan_path)
    session.say("    purgeable apply %s --path ~/mixes" % session.plan_path)
    return True


def step_apply(session: Session) -> bool:
    _header(
        session,
        6,
        "Act on the plan, reversibly",
        "The default moves items into the Trash. That is a rename, so it is "
        "instant and you can put anything back. It also frees zero bytes "
        "until the Trash is emptied, and this tool will say so rather than "
        "claim a win it did not deliver. Every warrant is re-checked first.",
    )
    the_plan = planmod.load(session.plan_path)
    estimated = the_plan.estimated_bytes()
    if not estimated:
        session.say("Nothing in the plan is actionable. Nothing to do.")
        return True

    dry = apply_plan(the_plan, session.context, mode=TRASH, dry_run=True)
    for outcome in dry.outcomes:
        session.say("  %-9s %s" % (outcome.action, outcome.path))
    session.say()
    session.say("Dry run above. Nothing has been touched.")

    if not _ask(
        session,
        "Move these to the Trash now (up to %s)?" % human(estimated),
        "purgeable apply %s --apply" % session.plan_path,
    ):
        return True

    result = apply_plan(the_plan, session.context, mode=TRASH, dry_run=False)
    session.staged += result.staged_bytes
    for outcome in result.outcomes:
        session.say("  %-9s %s" % (outcome.action, outcome.path))
        if outcome.reason:
            session.say("            %s" % outcome.reason)
    session.say()
    session.say(staged_line(len(result.acted()), result.staged_bytes))
    return True


def step_empty(session: Session) -> bool:
    _header(
        session,
        7,
        "Reclaim the space for real",
        "Until now nothing has been destroyed. Emptying the Trash is the one "
        "irreversible step, and it is the only one that returns blocks to the "
        "volume. Check the Trash in Finder first if you want to.",
    )
    if not session.staged:
        session.say("Nothing was staged, so there is nothing to reclaim.")
        session.say("If you staged items in an earlier run: purgeable empty --confirm")
        return True

    session.say("%s is staged in the Trash." % human(session.staged))
    if not _ask(
        session,
        "Empty the Trash now? This cannot be undone.",
        "purgeable empty --confirm",
    ):
        session.say("Left staged. The space comes back when you empty the Trash.")
        return True

    result = empty_trash()
    bracket = Bracket("/")
    bracket.before = 0
    bracket.after = result.measured_freed
    session.say()
    session.say(reclaim_line(session.staged, bracket))
    return True


STEPS = (
    step_doctor,
    step_scan,
    step_safe,
    step_suspects,
    step_plan,
    step_apply,
    step_empty,
)


def run(
    context: Context,
    plan_path: Optional[str] = None,
    interactive: Optional[bool] = None,
    out=None,
    progress: Optional[Progress] = None,
) -> int:
    session = Session(
        context=context,
        plan_path=plan_path or os.path.join(os.getcwd(), "purgeable-plan.json"),
        interactive=is_interactive() if interactive is None else interactive,
        out=out,
        progress=progress if progress is not None else Progress(),
    )

    session.say("purgeable walkthrough")
    session.say()
    session.say(
        "Seven steps, from measuring the disk to getting space back. Nothing "
        "is deleted without you saying yes, and the only irreversible step is "
        "the last one."
    )
    if not session.interactive:
        session.say()
        session.say(
            "Running non-interactively. Each step will print the exact command "
            "to run, and the walkthrough will stop before anything is touched."
        )

    for step in STEPS:
        if not step(session):
            return 1

    session.say()
    session.say(DIVIDER)
    session.say("Done. `purgeable ledger` shows what was removed and what came back.")
    session.say(
        "Run `purgeable scan --since auto` in a week to see what grew back and where."
    )
    return 0
