"""Tests for ranking, persistence, and growth attribution."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

import fixtures
from purgeable import scan as scanmod
from purgeable.scan import DEFAULT_ROOTS, Entry, Survey, diff, load, rate_per_day, save, scan


class ScanCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="purgeable-scan-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts) -> str:
        return os.path.join(self.tmp, *parts)


class TestDefaults(unittest.TestCase):
    def test_default_roots_reach_outside_home(self) -> None:
        """Three sessions ran du on $HOME alone and missed 260 GB."""
        self.assertIn("/Library", DEFAULT_ROOTS)
        self.assertIn("/Applications", DEFAULT_ROOTS)
        self.assertIn("~", DEFAULT_ROOTS)

    def test_home_is_not_the_only_root(self) -> None:
        self.assertGreater(len(DEFAULT_ROOTS), 1)


class TestScan(ScanCase):
    def test_children_are_measured_and_ranked_largest_first(self) -> None:
        fixtures.write(self.path("big", "a.bin"), fixtures.filler(400000, seed=1))
        fixtures.write(self.path("small", "b.bin"), fixtures.filler(4000, seed=2))

        survey = scan([self.tmp], depth=1)
        ranked = survey.ranked()

        self.assertGreaterEqual(len(ranked), 2)
        self.assertTrue(ranked[0].path.endswith("big"))
        self.assertGreater(ranked[0].real, ranked[-1].real)

    def test_a_shared_seen_set_stops_double_counting_across_siblings(self) -> None:
        """Sibling totals must never add up to more than the volume holds."""
        payload = fixtures.filler(200000, seed=3)
        first = fixtures.write(self.path("one", "shared.bin"), payload)
        os.makedirs(self.path("two"), exist_ok=True)
        os.link(first, self.path("two", "shared.bin"))

        survey = scan([self.tmp], depth=1)
        by_path = survey.by_path()

        total = sum(e.real for e in survey.entries)
        self.assertLess(
            total,
            2 * 200000,
            "the hardlinked blocks must be counted once across the whole scan",
        )
        self.assertEqual(len(by_path), 2)

    def test_missing_root_is_skipped_not_fatal(self) -> None:
        survey = scan([self.path("absent"), self.tmp], depth=1)
        self.assertNotIn(self.path("absent"), survey.roots)

    def test_loose_files_at_the_top_level_are_reported(self) -> None:
        """A 7.7 GB .dmg sitting loose is a finding, not just directories."""
        fixtures.write(self.path("UAD-v11.2.0-Mac.dmg"), fixtures.filler(50000))

        survey = scan([self.tmp], depth=1)

        paths = [e.path for e in survey.entries]
        self.assertIn(self.path("UAD-v11.2.0-Mac.dmg"), paths)

    def test_depth_zero_measures_the_root_as_one_entry(self) -> None:
        fixtures.write(self.path("a", "x.bin"), fixtures.filler(1000))
        fixtures.write(self.path("b", "y.bin"), fixtures.filler(1000))

        survey = scan([self.tmp], depth=0)

        self.assertEqual(len(survey.entries), 1)
        self.assertEqual(survey.entries[0].path, os.path.abspath(self.tmp))


class TestPersistence(ScanCase):
    def test_a_survey_round_trips_through_json(self) -> None:
        fixtures.write(self.path("a", "x.bin"), fixtures.filler(5000))
        survey = scan([self.tmp], depth=1)

        saved = save(survey, directory=self.path("surveys"))
        restored = load(saved)

        self.assertEqual(
            [e.path for e in restored.ranked()], [e.path for e in survey.ranked()]
        )
        self.assertEqual(restored.free, survey.free)
        self.assertEqual(restored.roots, survey.roots)

    def test_latest_finds_the_newest_file(self) -> None:
        directory = self.path("surveys")
        a = Survey(taken_at=1000.0, free=1, total=2)
        b = Survey(taken_at=2000.0, free=1, total=2)
        save(a, directory=directory)
        newest = save(b, directory=directory)

        self.assertEqual(os.path.basename(scanmod.latest(directory)), os.path.basename(newest))

    def test_latest_returns_none_for_an_empty_directory(self) -> None:
        self.assertIsNone(scanmod.latest(self.path("nothing-here")))


class TestGrowth(ScanCase):
    def _survey(self, taken_at, free, pairs):
        return Survey(
            taken_at=taken_at,
            free=free,
            total=1_000_000_000_000,
            entries=[Entry(path=p, real=v, apparent=v) for p, v in pairs],
        )

    def test_diff_attributes_growth_to_a_path(self) -> None:
        """The real question: the volume lost 50 GB -- to what?

        Measured on this machine, the answer was render output in one project
        directory, not the cache regrowth everyone assumed.
        """
        old = self._survey(0.0, 50_000_000_000, [("/x/slingerr", 8_200_000_000), ("/x/cache", 50_000_000_000)])
        new = self._survey(86400.0, 151_000_000, [("/x/slingerr", 34_000_000_000), ("/x/cache", 10_500_000_000)])

        changes = diff(old, new)

        self.assertEqual(changes[0].path, "/x/slingerr")
        self.assertEqual(changes[0].delta, 25_800_000_000)
        self.assertEqual(changes[-1].path, "/x/cache")
        self.assertLess(changes[-1].delta, 0)

    def test_new_and_gone_paths_are_flagged(self) -> None:
        old = self._survey(0.0, 10, [("/x/old", 100)])
        new = self._survey(86400.0, 10, [("/x/new", 200)])

        changes = {c.path: c for c in diff(old, new)}

        self.assertTrue(changes["/x/new"].is_new)
        self.assertTrue(changes["/x/old"].is_gone)

    def test_unchanged_paths_are_omitted(self) -> None:
        old = self._survey(0.0, 10, [("/x/same", 100)])
        new = self._survey(86400.0, 10, [("/x/same", 100)])

        self.assertEqual(diff(old, new), [])

    def test_rate_per_day_is_computed_from_free_space(self) -> None:
        old = self._survey(0.0, 50_000_000_000, [])
        new = self._survey(16 * 86400.0, 151_000_000, [])

        rate = rate_per_day(old, new)

        self.assertIsNotNone(rate)
        # 50 GB lost over 16 days is about 3 GB/day, not the 14 GB/day the
        # old hand-written note claimed.
        self.assertGreater(rate, 3.0e9)
        self.assertLess(rate, 3.2e9)

    def test_rate_refuses_to_divide_a_few_seconds_of_noise(self) -> None:
        old = self._survey(0.0, 1000, [])
        new = self._survey(5.0, 900, [])

        self.assertIsNone(rate_per_day(old, new))


if __name__ == "__main__":
    unittest.main()
