"""Tests for the measurement layer.

Each test is named after the wrong answer it prevents.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

import fixtures
from purgeable import volume
from purgeable.volume import Bracket, Snapshot, device_for, list_snapshots, measure


class TestOccupancy(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="purgeable-vol-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_hardlinked_file_counted_once(self) -> None:
        """Summing st_size over a tree double-counts hardlinked blocks.

        This is the uv cache trap. `uv cache clean` claimed 12.4 GiB and df
        moved 3 GB because the wheels were hardlinked into 20 venvs.
        """
        size = 1024 * 256
        directory = os.path.join(self.tmp, "cache")
        fixtures.hardlink_pair(directory, size=size)

        usage = measure(directory)

        self.assertEqual(usage.files, 2, "both paths should be visited")
        self.assertEqual(usage.hardlinked, 1, "the second path is the same inode")
        # apparent sees the bytes twice; real sees the blocks once.
        self.assertGreaterEqual(usage.apparent, size * 2)
        self.assertLess(
            usage.real,
            size * 2,
            "real occupancy must not double-count a hardlinked inode",
        )
        self.assertGreaterEqual(usage.real, size)

    def test_sparse_file_counted_by_blocks(self) -> None:
        """Docker.raw was 926 GB apparent and 30 GB real."""
        apparent = 64 * 1024 * 1024
        path = fixtures.sparse_file(os.path.join(self.tmp, "sparse", "Docker.raw"), apparent)

        usage = measure(os.path.dirname(path))

        self.assertEqual(usage.apparent, apparent)
        self.assertLess(
            usage.real,
            apparent,
            "a sparse file must report its block count, not its claimed size",
        )
        self.assertEqual(usage.sparse, 1)

    def test_multilinked_file_is_flagged_even_when_seen_once(self) -> None:
        """A link whose twin lives OUTSIDE the tree still pins the blocks."""
        inside = os.path.join(self.tmp, "inside")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(inside)
        os.makedirs(outside)
        target = fixtures.write(os.path.join(inside, "wheel.whl"), fixtures.filler(4096))
        os.link(target, os.path.join(outside, "wheel.whl"))

        usage = measure(inside)

        self.assertEqual(usage.hardlinked, 0, "only one path inside this tree")
        self.assertEqual(
            usage.multilinked,
            1,
            "st_nlink > 1 means deleting this tree alone frees nothing",
        )

    def test_measure_does_not_follow_symlinks(self) -> None:
        """A symlink must not drag content from outside into the total."""
        inside = os.path.join(self.tmp, "inside")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(inside)
        fixtures.write(os.path.join(outside, "big.bin"), fixtures.filler(1024 * 512))
        os.symlink(outside, os.path.join(inside, "link-to-outside"))

        usage = measure(inside)

        self.assertEqual(usage.symlinks, 1)
        self.assertLess(
            usage.apparent,
            1024 * 512,
            "following the symlink would have counted the outside tree",
        )

    def test_shared_seen_set_prevents_sibling_totals_exceeding_parent(self) -> None:
        directory = os.path.join(self.tmp, "cache")
        fixtures.hardlink_pair(directory, size=1024 * 128)

        seen = set()
        first = measure(directory, seen=seen)
        # Measuring again with the same seen set must find no new blocks.
        second = measure(directory, seen=seen)

        self.assertGreater(first.real, 0)
        self.assertEqual(second.real, 0, "every inode was already accounted for")

    def test_missing_path_reports_an_error_not_a_crash(self) -> None:
        usage = measure(os.path.join(self.tmp, "does-not-exist"))
        self.assertEqual(usage.errors, 1)
        self.assertEqual(usage.real, 0)


class TestBracket(unittest.TestCase):
    def test_bracket_reports_measured_delta_not_a_claim(self) -> None:
        readings = [1000, 1500]

        original = volume.free_bytes
        volume.free_bytes = lambda path="/": readings.pop(0)
        try:
            with Bracket() as bracket:
                pass
        finally:
            volume.free_bytes = original

        self.assertEqual(bracket.freed, 500)

    def test_divergence_flags_an_overclaim(self) -> None:
        """The uv numbers, verbatim: claimed 12.4 GiB, measured 3 GB."""
        bracket = Bracket()
        bracket.before = 0
        bracket.after = 3_000_000_000

        message = bracket.divergence(12_400_000_000)

        self.assertIsNotNone(message)
        self.assertIn("still referenced", message)

    def test_divergence_silent_when_the_numbers_agree(self) -> None:
        bracket = Bracket()
        bracket.before = 0
        bracket.after = 1_000_000

        self.assertIsNone(bracket.divergence(1_000_000))

    def test_bracket_does_not_swallow_an_exception(self) -> None:
        with self.assertRaises(ValueError):
            with Bracket():
                raise ValueError("the delete failed")

    def test_negative_freed_is_reported_not_clamped(self) -> None:
        """Another process writing during the operation is information."""
        bracket = Bracket()
        bracket.before = 5_000
        bracket.after = 4_000

        self.assertEqual(bracket.freed, -1_000)


class TestSnapshotParsing(unittest.TestCase):
    def _runner(self, out):
        return lambda cmd: out

    def test_parses_all_three_snapshots(self) -> None:
        snaps = list_snapshots("/", runner=self._runner(fixtures.DISKUTIL_SNAPSHOTS))

        self.assertEqual(len(snaps), 3)
        self.assertEqual(
            [s.disk for s in snaps],
            ["disk3s1s1"] * 3,
            "all three are owned by the sealed system volume",
        )

    def test_purgeable_no_is_parsed_as_false(self) -> None:
        snaps = list_snapshots("/", runner=self._runner(fixtures.DISKUTIL_SNAPSHOTS))

        self.assertTrue(all(not s.purgeable for s in snaps))

    def test_container_limiting_note_is_captured(self) -> None:
        """The booted system snapshot is the one that pins the container."""
        snaps = list_snapshots("/", runner=self._runner(fixtures.DISKUTIL_SNAPSHOTS))

        limiting = [s for s in snaps if s.limits_container]
        self.assertEqual(len(limiting), 1)
        self.assertTrue(limiting[0].name.startswith("com.apple.os.update-AAD61DF0"))

    def test_names_and_xids_are_read(self) -> None:
        snaps = list_snapshots("/", runner=self._runner(fixtures.DISKUTIL_SNAPSHOTS))

        self.assertEqual(snaps[2].name, "com.apple.os.update-MSUPrepareUpdate")
        self.assertEqual(snaps[2].xid, "19897089")
        self.assertTrue(all(s.is_os_update for s in snaps))

    def test_no_snapshots_returns_empty_not_none(self) -> None:
        self.assertEqual(list_snapshots("/", runner=lambda cmd: None), [])
        self.assertEqual(
            list_snapshots("/", runner=self._runner("Snapshots for disk3s5 (0 found)\n")),
            [],
        )


class TestDeviceLookup(unittest.TestCase):
    def test_device_for_strips_the_dev_prefix(self) -> None:
        device = device_for(
            "/System/Volumes/Data", runner=lambda cmd: fixtures.DF_DATA_VOLUME
        )
        self.assertEqual(device, "disk3s5")

    def test_device_for_returns_empty_on_failure(self) -> None:
        self.assertEqual(device_for("/nope", runner=lambda cmd: None), "")


if __name__ == "__main__":
    unittest.main()
