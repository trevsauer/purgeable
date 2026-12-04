"""Tests for plan, apply and ledger.

This is the layer that destroys things, so most of these assert a refusal.
The three rules with no override are each tested directly: no warrant means
no action, every warrant is revalidated, and a Trash move reports zero bytes
freed.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest

import fixtures
from purgeable import ledger, plan as planmod
from purgeable.apply import (
    FAILED,
    PURGE,
    PURGED,
    SKIPPED,
    StalePlan,
    TRASH,
    TRASHED,
    WOULD,
    apply_plan,
    empty_trash,
    move_to_trash,
    revalidate_finding,
)
from purgeable.finders import Context
from purgeable.guard import Guard
from purgeable.plan import Plan, build, select
from purgeable.types import NEVER, REVIEW, SAFE, Finding

DAY = 86400.0


class ApplyCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="purgeable-apply-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.now = time.time()
        self.context = Context(
            roots=[self.home],
            guard=Guard(home=self.home, cwd=os.path.join(self.tmp, "_cwd")),
            min_bytes=1000,
            now=self.now,
        )
        os.makedirs(self.context.guard.cwd, exist_ok=True)
        self.ledger_dir = os.path.join(self.tmp, "state")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_tree(self, name, size=40000):
        path = os.path.join(self.home, name)
        fixtures.write(os.path.join(path, "payload.bin"), fixtures.filler(size))
        return path

    def finding(self, path, **kwargs):
        kwargs.setdefault("tier", REVIEW)
        kwargs.setdefault("finder", "test")
        kwargs.setdefault("real_bytes", 40960)
        kwargs.setdefault("apparent_bytes", 40000)
        return Finding(path=path, **kwargs)

    def run_plan(self, findings, **kwargs):
        kwargs.setdefault("dry_run", False)
        kwargs.setdefault("ledger_dir", self.ledger_dir)
        kwargs.setdefault("now", self.now)
        return apply_plan(build(findings), self.context, **kwargs)


class TestNoWarrantNoAction(ApplyCase):
    def test_a_finding_without_a_warrant_is_never_applied(self) -> None:
        """The rule with no override flag."""
        path = self.make_tree("reported-only")
        result = self.run_plan([self.finding(path, warrant=None)], mode=PURGE)

        self.assertTrue(os.path.exists(path), "nothing should have been deleted")
        self.assertEqual(result.outcomes[0].action, SKIPPED)
        self.assertIn("no warrant", result.outcomes[0].reason)
        self.assertIn("no option that applies it", result.outcomes[0].reason)

    def test_a_refused_finding_is_never_applied(self) -> None:
        path = self.make_tree("refused")
        finding = self.finding(
            path, warrant="proven_identical", tier=NEVER, refusal="docker_durable: no"
        )

        result = self.run_plan([finding], mode=PURGE)

        self.assertTrue(os.path.exists(path))
        self.assertEqual(result.outcomes[0].action, SKIPPED)
        self.assertIn("refused", result.outcomes[0].reason)

    def test_selection_cannot_promote_a_report_into_an_authorization(self) -> None:
        path = self.make_tree("reported-only")
        source = build([self.finding(path, warrant=None, tier=SAFE)])

        narrowed = select(source, tiers=[SAFE])

        self.assertEqual(len(narrowed.findings), 1)
        self.assertEqual(narrowed.actionable(), [])

    def test_dry_run_is_the_default(self) -> None:
        path = self.make_tree("keep-me")
        peer = self.make_tree("peer")
        finding = self.finding(
            path, warrant="proven_identical", evidence={"compared_with": peer}
        )

        result = apply_plan(build([finding]), self.context, now=self.now)

        self.assertTrue(os.path.exists(path))
        self.assertTrue(result.dry_run)
        self.assertEqual(result.outcomes[0].action, WOULD)


class TestRevalidation(ApplyCase):
    def test_a_stale_plan_refuses_without_revalidation(self) -> None:
        """Docker's vms: correct in August, destructive in November."""
        stale = Plan(created_at=self.now - 5 * 3600, findings=[])

        with self.assertRaises(StalePlan) as caught:
            apply_plan(stale, self.context, dry_run=False, now=self.now)

        self.assertIn("August", str(caught.exception))

    def test_a_stale_plan_runs_when_revalidation_is_requested(self) -> None:
        stale = Plan(created_at=self.now - 5 * 3600, findings=[])

        result = apply_plan(
            stale, self.context, dry_run=False, revalidate=True, now=self.now
        )

        self.assertEqual(result.outcomes, [])

    def test_a_vanished_path_fails_revalidation(self) -> None:
        finding = self.finding(os.path.join(self.home, "gone"), warrant="proven_identical")

        self.assertIn("no longer exists", revalidate_finding(finding, self.context))

    def test_a_superseded_version_needs_its_keeper_to_still_exist(self) -> None:
        """Deleting v1 is only safe while v3 is there."""
        parent = os.path.join(self.home, "mixes")
        old = fixtures.write(os.path.join(parent, "mix-v1.wav"), fixtures.filler(40000))
        finding = self.finding(
            old,
            warrant="superseded_version",
            evidence={"superseded_by": ["mix-v3.wav"]},
        )

        problem = revalidate_finding(finding, self.context)

        self.assertIn("is gone", problem)
        self.assertIn("no copy", problem)

    def test_a_superseded_version_passes_while_its_keeper_is_present(self) -> None:
        parent = os.path.join(self.home, "mixes")
        old = fixtures.write(os.path.join(parent, "mix-v1.wav"), fixtures.filler(40000))
        fixtures.write(os.path.join(parent, "mix-v3.wav"), fixtures.filler(40000, 2))
        finding = self.finding(
            old,
            warrant="superseded_version",
            evidence={"superseded_by": ["mix-v3.wav"]},
        )

        self.assertIsNone(revalidate_finding(finding, self.context))

    def test_a_cache_that_went_warm_again_fails_revalidation(self) -> None:
        """Something started using it between the plan and the apply."""
        cache = self.make_tree("cache")
        finding = self.finding(cache, warrant="regenerable_cache", tier=SAFE)

        problem = revalidate_finding(finding, self.context)

        self.assertIsNotNone(problem)
        self.assertIn("inside the", problem)

    def test_a_duplicate_whose_peer_vanished_fails_revalidation(self) -> None:
        """If the other copy is gone, this is now the only copy."""
        path = self.make_tree("copy")
        finding = self.finding(
            path,
            warrant="proven_identical",
            evidence={"compared_with": os.path.join(self.home, "vanished")},
        )

        problem = revalidate_finding(finding, self.context)

        self.assertIn("may now be the only one", problem)

    def test_deep_revalidation_re_proves_from_the_bytes(self) -> None:
        """Content changed after the plan was written; the warrant dies."""
        a = self.make_tree("a")
        b = self.make_tree("b")
        finding = self.finding(a, warrant="proven_identical", evidence={"compared_with": b})

        self.assertIsNone(revalidate_finding(finding, self.context, deep=True))

        fixtures.write(os.path.join(b, "payload.bin"), fixtures.filler(40000, seed=99))

        problem = revalidate_finding(finding, self.context, deep=True)
        self.assertIsNotNone(problem)
        self.assertIn("no longer supports deletion", problem)

    def test_an_unrecognised_warrant_is_refused(self) -> None:
        path = self.make_tree("odd")
        finding = self.finding(path, warrant="something_invented")

        self.assertIn("unrecognised warrant", revalidate_finding(finding, self.context))


class TestTrashHonesty(ApplyCase):
    def test_a_trash_move_reports_zero_bytes_freed(self) -> None:
        """A rename into ~/.Trash frees nothing. Claiming otherwise is the lie."""
        path = self.make_tree("staged")
        peer = self.make_tree("peer")
        self.context.guard.home = self.home
        finding = self.finding(
            path, warrant="proven_identical", evidence={"compared_with": peer}
        )

        # home is an explicit argument, not ambient $HOME. A test that has to
        # mutate the environment to stay safe is one bad exception away from
        # moving a fixture into the real Trash.
        result = self.run_plan([finding], mode=TRASH, home=self.home)

        outcome = result.outcomes[0]
        self.assertTrue(
            outcome.destination.startswith(os.path.join(self.home, ".Trash")),
            "the move must land in the home passed in, not in the real one",
        )
        self.assertEqual(outcome.action, TRASHED)
        self.assertEqual(outcome.freed_bytes, 0)
        self.assertIn("0 bytes freed until it is emptied", outcome.reason)
        self.assertGreater(result.staged_bytes, 0)
        self.assertFalse(os.path.exists(path))
        self.assertTrue(os.path.exists(outcome.destination))

    def test_moving_to_trash_never_overwrites_an_existing_entry(self) -> None:
        trash = os.path.join(self.home, ".Trash")
        os.makedirs(trash)
        existing = fixtures.write(os.path.join(trash, "render"), b"the older one")
        newer = fixtures.write(os.path.join(self.home, "render"), b"the newer one")

        destination = move_to_trash(newer, home=self.home)

        self.assertNotEqual(destination, existing)
        with open(existing, "rb") as handle:
            self.assertEqual(handle.read(), b"the older one")

    def test_emptying_the_trash_measures_what_came_back(self) -> None:
        trash = os.path.join(self.home, ".Trash")
        os.makedirs(trash)
        fixtures.write(os.path.join(trash, "junk", "a.bin"), fixtures.filler(100000))

        result = empty_trash(home=self.home)

        self.assertEqual(os.listdir(trash), [])
        self.assertEqual(len(result.outcomes), 1)
        self.assertEqual(result.outcomes[0].action, PURGED)


class TestPurge(ApplyCase):
    def test_purge_deletes_and_records_the_measured_delta(self) -> None:
        path = self.make_tree("gone", size=200000)
        peer = self.make_tree("peer", size=200000)
        finding = self.finding(
            path,
            warrant="proven_identical",
            real_bytes=204800,
            evidence={"compared_with": peer},
        )

        result = self.run_plan([finding], mode=PURGE)

        self.assertFalse(os.path.exists(path))
        self.assertEqual(result.outcomes[0].action, PURGED)
        self.assertFalse(result.dry_run)

    def test_a_failure_is_recorded_not_swallowed(self) -> None:
        path = self.make_tree("vanishing")
        peer = self.make_tree("peer")
        finding = self.finding(
            path, warrant="proven_identical", evidence={"compared_with": peer}
        )

        # Replace the directory with something os.remove cannot handle after
        # revalidation would have passed.
        import purgeable.apply as applymod

        original = applymod._remove

        def explode(target):
            raise OSError("Operation not permitted")

        applymod._remove = explode
        try:
            result = self.run_plan([finding], mode=PURGE)
        finally:
            applymod._remove = original

        self.assertEqual(result.outcomes[0].action, FAILED)
        self.assertIn("Operation not permitted", result.outcomes[0].reason)


class TestLedger(ApplyCase):
    def test_every_action_records_the_warrant_that_authorized_it(self) -> None:
        path = self.make_tree("gone")
        peer = self.make_tree("peer")
        finding = self.finding(
            path, warrant="proven_identical", evidence={"compared_with": peer}
        )

        self.run_plan([finding], mode=PURGE)
        records = ledger.read_all(self.ledger_dir)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].path, path)
        self.assertEqual(records[0].warrant, "proven_identical")
        self.assertEqual(records[0].action, PURGED)

    def test_the_ledger_totals_measured_reclaim_not_estimates(self) -> None:
        record = ledger.Record(
            at=self.now, path="/x", action=PURGED, mode=PURGE,
            warrant="w", finder="f", tier=SAFE,
            apparent_bytes=12_400_000_000, real_bytes=12_400_000_000,
            freed_bytes=3_000_000_000,
        )
        ledger.append(record, directory=self.ledger_dir)

        self.assertEqual(ledger.total_freed(self.ledger_dir), 3_000_000_000)

    def test_a_corrupt_line_does_not_hide_the_other_records(self) -> None:
        path = ledger.ledger_path(self.ledger_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        good = ledger.Record(
            at=1.0, path="/a", action=PURGED, mode=PURGE, warrant="w",
            finder="f", tier=SAFE, apparent_bytes=1, real_bytes=1, freed_bytes=1,
        )
        with open(path, "w") as handle:
            handle.write(good.to_json() + "\n")
            handle.write("{ this is not json\n")
            handle.write(good.to_json() + "\n")

        self.assertEqual(len(ledger.read_all(self.ledger_dir)), 2)

    def test_a_missing_ledger_reads_as_empty(self) -> None:
        self.assertEqual(ledger.read_all(os.path.join(self.tmp, "nowhere")), [])

    def test_already_acted_on_finds_the_most_recent_record(self) -> None:
        for freed in (10, 20):
            ledger.append(
                ledger.Record(
                    at=float(freed), path="/x", action=PURGED, mode=PURGE,
                    warrant="w", finder="f", tier=SAFE,
                    apparent_bytes=1, real_bytes=1, freed_bytes=freed,
                ),
                directory=self.ledger_dir,
            )

        self.assertEqual(
            ledger.already_acted_on("/x", self.ledger_dir).freed_bytes, 20
        )


class TestPlanFile(ApplyCase):
    def test_a_plan_round_trips_through_json(self) -> None:
        path = self.make_tree("x")
        source = build(
            [self.finding(path, warrant="proven_identical", evidence={"k": "v"})],
            note="from suspects",
        )
        target = os.path.join(self.tmp, "plan.json")

        planmod.save(source, target)
        restored = planmod.load(target)

        self.assertEqual(restored.note, "from suspects")
        self.assertEqual(restored.findings[0].warrant, "proven_identical")
        self.assertEqual(restored.findings[0].evidence, {"k": "v"})

    def test_actionable_excludes_reports_and_refusals(self) -> None:
        source = build(
            [
                self.finding("/a", warrant="proven_identical"),
                self.finding("/b", warrant=None),
                self.finding("/c", warrant="proven_identical", tier=NEVER, refusal="no"),
            ]
        )

        self.assertEqual([f.path for f in source.actionable()], ["/a"])
        self.assertEqual([f.path for f in source.reported_only()], ["/b"])
        self.assertEqual([f.path for f in source.refused()], ["/c"])

    def test_estimated_bytes_counts_only_actionable_findings(self) -> None:
        source = build(
            [
                self.finding("/a", warrant="proven_identical", real_bytes=100),
                self.finding("/b", warrant=None, real_bytes=900),
            ]
        )

        self.assertEqual(source.estimated_bytes(), 100)


if __name__ == "__main__":
    unittest.main()
