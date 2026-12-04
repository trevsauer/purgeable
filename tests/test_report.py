"""Tests for what the user actually reads.

Output is part of the product here. A tool that overstates its own reclaim is
the problem this one was built to avoid, so the honesty rules are asserted on
the rendered text, not just on the numbers behind it.
"""

from __future__ import annotations

import unittest

import fixtures  # noqa: F401  (keeps src/ on sys.path)
from purgeable.report import (
    capacity_line,
    findings_table,
    growth_table,
    rate_line,
    reclaim_line,
    staged_line,
    survey_table,
)
from purgeable.scan import Entry, Growth, Survey
from purgeable.types import NEVER, REVIEW, SAFE, Finding, human
from purgeable.volume import Bracket


def survey(free, total, entries=()):
    return Survey(
        taken_at=0.0,
        free=free,
        total=total,
        entries=[Entry(path=p, real=r, apparent=a, sparse=s, multilinked=m)
                 for p, r, a, s, m in entries],
    )


class TestCapacity(unittest.TestCase):
    def test_a_full_volume_says_tools_will_break(self) -> None:
        """At 151 MB free, Claude Code could not create its session directory."""
        line = capacity_line(survey(151_000_000, 995_000_000_000))

        self.assertIn("100% used", line)
        self.assertIn("break tools", line)

    def test_a_merely_low_volume_says_running_low(self) -> None:
        line = capacity_line(survey(44_000_000_000, 995_000_000_000))

        self.assertIn("running low", line)
        self.assertNotIn("break tools", line)

    def test_a_healthy_volume_gets_no_warning(self) -> None:
        line = capacity_line(survey(500_000_000_000, 995_000_000_000))

        self.assertNotIn("running low", line)
        self.assertNotIn("break tools", line)


class TestSurveyTable(unittest.TestCase):
    def test_a_sparse_file_shows_its_claimed_size_beside_the_real_one(self) -> None:
        """Docker.raw: 926 GB claimed, 30 GB real. One number cannot say that."""
        table = survey_table(
            survey(
                1_000, 1_000_000,
                [("/x/Docker.raw", 30_000_000_000, 926_000_000_000, 1, 0)],
            )
        )

        self.assertIn("1 sparse", table)
        self.assertIn("claims", table)
        self.assertIn(human(926_000_000_000), table)
        self.assertIn(human(30_000_000_000), table)

    def test_hardlinked_content_warns_that_deleting_frees_less(self) -> None:
        """The uv case: 12.4 GiB of wheels hardlinked into 20 venvs."""
        table = survey_table(
            survey(1_000, 1_000_000, [("/x/.cache/uv", 3_000_000_000, 3_000_000_000, 0, 42)])
        )

        self.assertIn("hardlinked elsewhere", table)
        self.assertIn("frees less", table)

    def test_empty_survey_does_not_crash(self) -> None:
        self.assertEqual(survey_table(survey(1, 2)), "nothing measured")


class TestGrowthOutput(unittest.TestCase):
    def test_growth_and_shrinkage_are_separated(self) -> None:
        changes = [
            Growth(path="/x/slingerr", before=8_200_000_000, after=34_000_000_000),
            Growth(path="/x/cache", before=50_000_000_000, after=10_500_000_000),
        ]

        table = growth_table(changes)

        self.assertIn("GREW", table)
        self.assertIn("SHRANK", table)
        self.assertIn("/x/slingerr", table)

    def test_new_and_gone_are_labelled(self) -> None:
        changes = [
            Growth(path="/x/mixes", before=0, after=26_000_000_000),
            Growth(path="/x/dmg", before=7_700_000_000, after=0),
        ]

        table = growth_table(changes)

        self.assertIn("(new)", table)
        self.assertIn("(gone)", table)

    def test_no_change_says_so(self) -> None:
        self.assertIn("no change", growth_table([]))

    def test_rate_line_refuses_to_invent_a_number(self) -> None:
        self.assertIn("no rate to report", rate_line(None))

    def test_rate_line_reports_loss_per_day(self) -> None:
        self.assertIn("lost", rate_line(3.1e9))


class TestReclaimHonesty(unittest.TestCase):
    def _bracket(self, freed):
        bracket = Bracket()
        bracket.before = 0
        bracket.after = freed
        return bracket

    def test_measured_is_printed_beside_claimed(self) -> None:
        line = reclaim_line(12_400_000_000, self._bracket(3_000_000_000))

        self.assertIn("estimated up to", line)
        self.assertIn("actually gained", line)

    def test_an_overclaim_is_explained_not_hidden(self) -> None:
        """uv printed 12.4 GiB removed while df moved 3 GB."""
        line = reclaim_line(12_400_000_000, self._bracket(3_000_000_000))

        self.assertIn("note:", line)
        self.assertIn("still referenced", line)

    def test_agreeing_numbers_need_no_note(self) -> None:
        line = reclaim_line(1_000_000_000, self._bracket(1_000_000_000))

        self.assertNotIn("note:", line)

    def test_a_trash_move_claims_zero_bytes_freed(self) -> None:
        """A rename into ~/.Trash frees nothing. Saying otherwise is the lie."""
        line = staged_line(27, 18_000_000_000)

        self.assertIn("gained 0 bytes", line)
        self.assertIn("rename, not a delete", line)
        self.assertIn("purgeable empty --confirm", line)


class TestFindingsTable(unittest.TestCase):
    def test_a_finding_without_a_warrant_says_it_cannot_be_applied(self) -> None:
        table = findings_table(
            [Finding(path="/x/maybe", real_bytes=100, tier=REVIEW, finder="sprawl")]
        )

        self.assertIn("no warrant", table)
        self.assertIn("cannot be applied", table)

    def test_a_refusal_is_shown_with_its_reason(self) -> None:
        table = findings_table(
            [
                Finding(
                    path="/x/vms",
                    real_bytes=21_000_000_000,
                    tier=NEVER,
                    refusal="docker_durable: named volumes do not come back",
                )
            ]
        )

        self.assertIn("refused:", table)
        self.assertIn("named volumes do not come back", table)

    def test_a_safe_finding_states_its_rebuild_cost(self) -> None:
        """"Free" is not free if it costs a 1.5 GB download to get back."""
        table = findings_table(
            [
                Finding(
                    path="/x/.cache/huggingface",
                    real_bytes=3_500_000_000,
                    tier=SAFE,
                    warrant="regenerable_cache",
                    finder="coldcache",
                    rebuild_cost="re-downloads 3.5 GB from the HuggingFace hub",
                )
            ]
        )

        self.assertIn("cost to rebuild", table)
        self.assertIn("re-downloads 3.5 GB", table)
        self.assertIn("warrant: regenerable_cache", table)

    def test_tiers_are_captioned_so_the_reader_knows_the_stakes(self) -> None:
        table = findings_table(
            [
                Finding(path="/a", real_bytes=1, tier=SAFE, warrant="w", finder="f"),
                Finding(path="/b", real_bytes=1, tier=REVIEW, warrant="w", finder="f"),
            ]
        )

        self.assertIn("The cost is a re-download, not lost work.", table)
        self.assertIn("This is your data.", table)

    def test_evidence_is_hidden_unless_asked_for(self) -> None:
        finding = Finding(
            path="/a",
            real_bytes=1,
            tier=REVIEW,
            warrant="proven_subset",
            finder="dupes",
            evidence={"only_in_b_count": 3},
        )

        self.assertNotIn("only_in_b_count", findings_table([finding]))
        self.assertIn("only_in_b_count", findings_table([finding], show_evidence=True))

    def test_empty_list_says_so(self) -> None:
        self.assertEqual(findings_table([]), "no candidates found")


if __name__ == "__main__":
    unittest.main()
