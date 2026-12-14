"""Tests for the command line surface.

The habit under test: no subcommand touches anything without --apply, and
--apply still cannot act on a finding with no warrant.
"""

from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

import fixtures
from purgeable import plan as planmod
from purgeable.cli import _size, build_parser, main
from purgeable.plan import build
from purgeable.types import REVIEW, Finding


class CliCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="purgeable-cli-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts) -> str:
        return os.path.join(self.tmp, *parts)

    def run_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            code = main(argv)
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        return code, out.getvalue(), err.getvalue()


class TestParser(unittest.TestCase):
    def test_every_command_is_registered(self) -> None:
        parser = build_parser()
        for command in ("scan", "safe", "suspects", "prove", "apply", "ledger", "empty"):
            args = parser.parse_args([command] + _minimal_args(command))
            self.assertEqual(args.command, command)

    def test_trash_is_the_default_mode(self) -> None:
        args = build_parser().parse_args(["safe"])
        self.assertEqual(args.mode, "trash")

    def test_apply_defaults_to_off(self) -> None:
        args = build_parser().parse_args(["safe"])
        self.assertFalse(args.apply)

    def test_trash_and_purge_are_mutually_exclusive(self) -> None:
        # argparse writes its usage to the real stderr before exiting. Capture
        # it, or a passing suite prints what looks like an error.
        stderr = sys.stderr
        sys.stderr = io.StringIO()
        try:
            with self.assertRaises(SystemExit):
                build_parser().parse_args(["safe", "--trash", "--purge"])
        finally:
            sys.stderr = stderr

    def test_default_roots_reach_outside_home(self) -> None:
        args = build_parser().parse_args(["scan"])
        self.assertIn("/Library", args.roots)
        self.assertIn("/Applications", args.roots)


class TestSizeParsing(unittest.TestCase):
    def test_suffixes_are_accepted(self) -> None:
        self.assertEqual(_size("50MB"), 50_000_000)
        self.assertEqual(_size("2G"), 2_000_000_000)
        self.assertEqual(_size("1024"), 1024)
        self.assertEqual(_size("1.5G"), 1_500_000_000)


class TestProveCommand(CliCase):
    def test_a_refuted_pair_prints_no_warrant(self) -> None:
        a, b = fixtures.equal_size_different_content(self.tmp, size=4096)

        code, out, _ = self.run_cli(["prove", a, b])

        self.assertEqual(code, 0)
        self.assertIn("A != B", out)
        self.assertIn("does not authorize a deletion", out)

    def test_an_identical_pair_prints_its_warrant(self) -> None:
        payload = fixtures.filler(4096, seed=3)
        a = fixtures.write(self.path("a", "x.bin"), payload)
        b = fixtures.write(self.path("b", "x.bin"), payload)

        code, out, _ = self.run_cli(["prove", os.path.dirname(a), os.path.dirname(b)])

        self.assertEqual(code, 0)
        self.assertIn("A == B", out)
        self.assertIn("warrant: proven_identical", out)

    def test_a_tar_pair_reports_the_size_only_caveat(self) -> None:
        import tarfile

        payload = fixtures.filler(1024, seed=8)
        source = fixtures.write(self.path("src", "a.wav"), payload)
        archive = self.path("pack.tar")
        with tarfile.open(archive, "w") as handle:
            handle.add(source, arcname="pack/a.wav")
        extracted = self.path("out")
        fixtures.write(os.path.join(extracted, "a.wav"), payload)

        code, out, _ = self.run_cli(["prove", archive, extracted])

        self.assertIn("NOT grounds for deletion", out)
        self.assertIn("does not authorize a deletion", out)


class TestApplyCommand(CliCase):
    def _plan_file(self, findings, note="test"):
        target = self.path("plan.json")
        planmod.save(build(findings, note=note), target)
        return target

    def test_apply_without_the_flag_is_a_dry_run(self) -> None:
        tree = self.path("home", "doomed")
        fixtures.write(os.path.join(tree, "x.bin"), fixtures.filler(40000))
        peer = self.path("home", "peer")
        fixtures.write(os.path.join(peer, "x.bin"), fixtures.filler(40000))
        plan_file = self._plan_file(
            [
                Finding(
                    path=tree,
                    tier=REVIEW,
                    warrant="proven_identical",
                    finder="dupes",
                    real_bytes=40960,
                    evidence={"compared_with": peer},
                )
            ]
        )

        code, out, _ = self.run_cli(["apply", plan_file])

        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(tree), "a dry run must not delete")
        self.assertIn("dry run", out.lower())
        self.assertIn("--apply", out)

    def test_apply_refuses_a_finding_with_no_warrant(self) -> None:
        tree = self.path("home", "reported")
        fixtures.write(os.path.join(tree, "x.bin"), fixtures.filler(40000))
        plan_file = self._plan_file(
            [Finding(path=tree, tier=REVIEW, warrant=None, finder="sprawl")]
        )

        code, out, _ = self.run_cli(["apply", plan_file, "--apply", "--purge"])

        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(tree), "no warrant means no action, with --apply too")
        self.assertIn("no warrant", out)

    def test_a_stale_plan_is_refused_with_a_reason(self) -> None:
        plan_file = self.path("stale.json")
        stale = build([])
        stale.created_at = 0.0
        planmod.save(stale, plan_file)

        code, _, err = self.run_cli(["apply", plan_file, "--apply"])

        # 2 is the documented "refused" code, distinct from 1 for an error, so
        # a script can tell a safety refusal from a crash.
        self.assertEqual(code, 2)
        self.assertIn("refusing to run", err)
        self.assertIn("August", err)

    def test_an_unreadable_plan_exits_nonzero(self) -> None:
        code, _, err = self.run_cli(["apply", self.path("nope.json")])

        self.assertEqual(code, 1)
        self.assertIn("cannot read", err)


class TestEmptyCommand(CliCase):
    def test_empty_requires_confirmation(self) -> None:
        code, _, err = self.run_cli(["empty"])

        self.assertEqual(code, 2)
        self.assertIn("cannot be undone", err)
        self.assertIn("--confirm", err)


class TestNoArguments(CliCase):
    def test_bare_invocation_prints_help(self) -> None:
        code, out, _ = self.run_cli([])

        self.assertEqual(code, 0)
        self.assertIn("only with proof", out)
        self.assertIn("Dry run is the default", out)


def _minimal_args(command):
    if command == "prove":
        return ["/a", "/b"]
    if command == "apply":
        return ["plan.json"]
    return []


if __name__ == "__main__":
    unittest.main()
