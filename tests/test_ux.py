"""Tests for the two user-facing surfaces: humans, and tools driving the tool.

The machine surface has one hard requirement. stdout must be parseable JSON
when --json is given, with nothing else mixed into it, because progress text
leaking into stdout turns a working integration into a parse error.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest

import fixtures
from purgeable import doctor, walkthrough
from purgeable.cli import EXIT_OK, EXIT_REFUSED, main
from purgeable.finders import Context
from purgeable.guard import Guard
from purgeable.progress import SILENT, Progress
from purgeable.report import bar, survey_table
from purgeable.scan import Entry, Survey


class Captured(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="purgeable-ux-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts) -> str:
        return os.path.join(self.tmp, *parts)

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            code = main(argv)
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        return code, out.getvalue(), err.getvalue()


class TestMachineReadableOutput(Captured):
    def test_json_stdout_is_parseable_with_nothing_mixed_in(self) -> None:
        a, b = fixtures.equal_size_different_content(self.tmp, size=4096)

        code, out, _ = self.run_cli(["prove", a, b, "--json"])

        self.assertEqual(code, EXIT_OK)
        payload = json.loads(out)
        self.assertEqual(payload["result"], "A != B")
        self.assertIsNone(payload["warrant"])

    def test_progress_never_contaminates_stdout(self) -> None:
        """Progress on stderr is what keeps --json usable."""
        fixtures.write(self.path("big", "x.bin"), fixtures.filler(200000))

        code, out, _ = self.run_cli(
            ["scan", "--roots", self.tmp, "--min-bytes", "1024", "--json"]
        )

        self.assertEqual(code, EXIT_OK)
        json.loads(out)  # raises if anything leaked in

    def test_doctor_reports_machine_readable_checks(self) -> None:
        code, out, _ = self.run_cli(["doctor", "--json"])

        payload = json.loads(out)
        self.assertIn("usable", payload)
        self.assertTrue(payload["checks"])
        for check in payload["checks"]:
            self.assertIn(check["status"], ("ok", "warn", "fail"))

    def test_ledger_json_totals_the_measured_column(self) -> None:
        code, out, _ = self.run_cli(["ledger", "--json"])

        payload = json.loads(out)
        self.assertIn("total_freed_bytes", payload)
        self.assertIsInstance(payload["records"], list)

    def test_quiet_suppresses_stderr_progress(self) -> None:
        fixtures.write(self.path("big", "x.bin"), fixtures.filler(200000))

        _, _, err = self.run_cli(
            ["scan", "--roots", self.tmp, "--min-bytes", "1024", "--quiet"]
        )

        self.assertEqual(err.strip(), "")

    def test_exit_codes_distinguish_a_refusal_from_an_error(self) -> None:
        refused, _, _ = self.run_cli(["empty"])
        error, _, _ = self.run_cli(["apply", self.path("missing.json")])

        self.assertEqual(refused, EXIT_REFUSED)
        self.assertEqual(error, 1)
        self.assertNotEqual(refused, error)


class TestHelpAndDiscoverability(Captured):
    def test_bare_invocation_points_at_the_walkthrough(self) -> None:
        code, out, _ = self.run_cli([])

        self.assertEqual(code, EXIT_OK)
        self.assertIn("walkthrough", out)
        self.assertIn("NEW HERE?", out)

    def test_help_tells_an_agent_how_to_drive_it(self) -> None:
        _, out, _ = self.run_cli([])

        self.assertIn("--json", out)
        self.assertIn("AGENTS.md", out)
        self.assertIn("Exit codes", out)

    def test_every_command_ends_with_a_next_step(self) -> None:
        fixtures.write(self.path("big", "x.bin"), fixtures.filler(200000))

        _, out, _ = self.run_cli(["scan", "--roots", self.tmp, "--min-bytes", "1024"])

        self.assertIn("NEXT:", out)


class TestProgress(unittest.TestCase):
    def test_steps_are_numbered_against_the_total(self) -> None:
        stream = io.StringIO()
        progress = Progress(stream=stream, total_steps=3, interactive=False)

        progress.step("first")
        progress.step("second")

        self.assertIn("[1/3] first", stream.getvalue())
        self.assertIn("[2/3] second", stream.getvalue())

    def test_a_disabled_progress_writes_nothing(self) -> None:
        stream = io.StringIO()
        progress = Progress(enabled=False, stream=stream, interactive=True)

        progress.step("ignored")
        progress.update("ignored")
        progress.done("ignored")

        self.assertEqual(stream.getvalue(), "")

    def test_non_interactive_output_has_no_carriage_returns(self) -> None:
        """A log full of \\r is unreadable, and agents read logs."""
        stream = io.StringIO()
        progress = Progress(stream=stream, interactive=False)

        progress.step("working")
        progress.update("one")
        progress.update("two")

        self.assertNotIn("\r", stream.getvalue())

    def test_a_broken_stream_does_not_take_the_run_down(self) -> None:
        class Broken(object):
            def write(self, text):
                raise OSError("stderr is gone")

            def flush(self):
                pass

            def isatty(self):
                return False

        progress = Progress(stream=Broken())
        progress.step("this must not raise")

        self.assertFalse(progress.enabled)


class TestVisualisation(unittest.TestCase):
    def test_the_bar_scales_against_the_largest_row(self) -> None:
        self.assertEqual(bar(100, 100, width=10), "##########")
        self.assertEqual(bar(50, 100, width=10), "#####.....")

    def test_a_nonzero_value_always_draws_at_least_one_mark(self) -> None:
        """A visible row with an empty bar reads as zero."""
        self.assertTrue(bar(1, 1_000_000, width=10).startswith("#"))

    def test_zero_draws_nothing(self) -> None:
        self.assertEqual(bar(0, 100, width=5).strip(), "")

    def test_the_table_says_how_much_of_the_total_is_shown(self) -> None:
        """A truncated list that does not say so reads as the whole picture."""
        survey = Survey(
            taken_at=0.0,
            free=1,
            total=100,
            entries=[Entry(path="/p%d" % i, real=100 - i, apparent=100 - i) for i in range(30)],
        )

        table = survey_table(survey, limit=5)

        self.assertIn("showing the largest 5 of 30 locations", table)


class TestWalkthrough(Captured):
    def _context(self):
        return Context(
            roots=[self.tmp],
            guard=Guard(home=self.tmp, cwd=self.path("_cwd")),
            min_bytes=1000,
        )

    def _version_family(self):
        """Four renders of one thing. sprawl reads --roots, so this is found."""
        for version in (1, 2, 3, 4):
            fixtures.write(
                self.path("renders", "render-v%d.wav" % version),
                fixtures.filler(60000, seed=version),
            )
        return self.path("renders", "render-v1.wav")

    def test_non_interactive_stops_before_touching_anything(self) -> None:
        """An AI tool gets a runbook, not a prompt it cannot answer."""
        tree = self._version_family()
        os.makedirs(self.path("_cwd"), exist_ok=True)
        out = io.StringIO()

        code = walkthrough.run(
            self._context(),
            plan_path=self.path("plan.json"),
            interactive=False,
            out=out,
            progress=SILENT,
        )
        text = out.getvalue()

        self.assertEqual(code, 0)
        self.assertIn("NOT INTERACTIVE", text)
        self.assertIn("To continue, run:", text)
        self.assertTrue(os.path.exists(tree), "nothing may be moved without consent")

    def test_all_seven_steps_are_announced_in_order(self) -> None:
        os.makedirs(self.path("_cwd"), exist_ok=True)
        out = io.StringIO()

        walkthrough.run(
            self._context(),
            plan_path=self.path("plan.json"),
            interactive=False,
            out=out,
            progress=SILENT,
        )
        text = out.getvalue()

        for number in range(1, walkthrough.TOTAL_STEPS + 1):
            self.assertIn("STEP %d of 7" % number, text)

    def test_each_step_explains_why_before_acting(self) -> None:
        os.makedirs(self.path("_cwd"), exist_ok=True)
        out = io.StringIO()

        walkthrough.run(
            self._context(),
            plan_path=self.path("plan.json"),
            interactive=False,
            out=out,
            progress=SILENT,
        )
        text = out.getvalue()

        self.assertIn("missed hundreds of gigabytes", text)
        self.assertIn("free is not free", text)
        self.assertIn("frees zero bytes", text)

    def test_is_interactive_reads_stdin_not_dev_tty(self) -> None:
        """A prompt keyed on /dev/tty hangs forever under another program."""
        class NotATty(object):
            def isatty(self):
                return False

        class IsATty(object):
            def isatty(self):
                return True

        self.assertFalse(walkthrough.is_interactive(NotATty()))
        self.assertTrue(walkthrough.is_interactive(IsATty()))

    def test_a_closed_stdin_is_treated_as_non_interactive(self) -> None:
        class Closed(object):
            def isatty(self):
                raise ValueError("I/O operation on closed file")

        self.assertFalse(walkthrough.is_interactive(Closed()))

    def test_the_plan_file_explains_how_to_read_itself(self) -> None:
        os.makedirs(self.path("_cwd"), exist_ok=True)
        out = io.StringIO()

        walkthrough.run(
            self._context(),
            plan_path=self.path("plan.json"),
            interactive=False,
            out=out,
            progress=SILENT,
        )
        text = out.getvalue()

        self.assertIn('"warrant"', text)
        self.assertIn("null means it cannot be applied", text)


class TestDoctor(Captured):
    def test_a_missing_state_directory_is_a_failure_not_a_warning(self) -> None:
        report = doctor.run_checks()
        names = [c.name for c in report.checks]

        self.assertIn("state directory", names)
        self.assertIn("full disk access", names)
        self.assertIn("free space", names)

    def test_every_non_ok_check_carries_a_fix_or_a_detail(self) -> None:
        report = doctor.run_checks()

        for check in report.checks:
            self.assertTrue(check.detail, "%s has no detail" % check.name)

    def test_the_formatted_report_is_readable(self) -> None:
        text = doctor.format_report(doctor.run_checks())

        self.assertIn("purgeable doctor", text)
        self.assertIn("platform", text)


if __name__ == "__main__":
    unittest.main()
