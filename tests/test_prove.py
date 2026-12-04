"""Tests for the four-verdict comparator.

The two tests that matter most are the ones that must NOT return a warrant:
equal size with different content, and a superset mistaken for a duplicate.
Both are drawn from real near-misses.
"""

from __future__ import annotations

import os
import shutil
import tarfile
import tempfile
import unittest
import zipfile

import fixtures
from purgeable.prove import (
    A_SUBSET,
    B_SUBSET,
    CHECKSUM,
    CONTENT,
    DIFFERENT,
    EQUAL,
    SIZE_ONLY,
    archive_entries,
    prove,
    prove_archive_against_dir,
    prove_files,
    prove_trees,
)


class ProveCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="purgeable-prove-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts) -> str:
        return os.path.join(self.tmp, *parts)


class TestTrees(ProveCase):
    def test_equal_size_different_content_is_not_a_duplicate(self) -> None:
        """The vinyl-gift pair: 782 MB each, name says BACKUP, content differs.

        Both sides also hold a shared filename whose bytes differ, which must
        settle the verdict on its own.
        """
        a, b = fixtures.equal_size_different_content(self.tmp)

        # The premise of the trap: the totals really are identical.
        self.assertEqual(_tree_bytes(a), _tree_bytes(b))

        verdict = prove_trees(a, b)

        self.assertEqual(verdict.result, DIFFERENT)
        self.assertIsNone(verdict.warrant, "a differing tree must never authorize a delete")
        self.assertIsNone(verdict.redundant)
        self.assertGreater(verdict.evidence["content_mismatch_count"], 0)

    def test_superset_is_never_proposed_for_deletion(self) -> None:
        """PRESETGROUND was recorded as a duplicate and was a strict superset.

        The subset may be deleted. The superset holds original work and must
        never be named as redundant.
        """
        big, small = fixtures.subset_tree(self.tmp)

        verdict = prove_trees(big, small)

        self.assertEqual(verdict.result, B_SUBSET)
        self.assertEqual(verdict.redundant, small)
        self.assertNotEqual(verdict.redundant, big)
        self.assertEqual(verdict.warrant, "proven_subset")

    def test_subset_direction_follows_the_argument_order(self) -> None:
        big, small = fixtures.subset_tree(self.tmp)

        verdict = prove_trees(small, big)

        self.assertEqual(verdict.result, A_SUBSET)
        self.assertEqual(verdict.redundant, small)

    def test_identical_trees_are_equal_and_name_no_redundant_side(self) -> None:
        """Choosing which of two identical copies to keep is the caller's job."""
        a = self.path("one")
        b = self.path("two")
        for root in (a, b):
            fixtures.write(os.path.join(root, "x.bin"), fixtures.filler(2048, seed=5))
            fixtures.write(os.path.join(root, "n", "y.bin"), fixtures.filler(1024, seed=6))

        verdict = prove_trees(a, b)

        self.assertEqual(verdict.result, EQUAL)
        self.assertEqual(verdict.warrant, "proven_identical")
        self.assertIsNone(verdict.redundant)

    def test_name_sets_diverging_both_ways_is_different(self) -> None:
        a = self.path("a")
        b = self.path("b")
        shared = fixtures.filler(512, seed=9)
        fixtures.write(os.path.join(a, "shared.bin"), shared)
        fixtures.write(os.path.join(a, "only_a.bin"), fixtures.filler(512, seed=10))
        fixtures.write(os.path.join(b, "shared.bin"), shared)
        fixtures.write(os.path.join(b, "only_b.bin"), fixtures.filler(512, seed=11))

        verdict = prove_trees(a, b)

        self.assertEqual(verdict.result, DIFFERENT)
        self.assertIsNone(verdict.warrant)

    def test_ds_store_noise_does_not_change_the_verdict(self) -> None:
        a = self.path("a")
        b = self.path("b")
        payload = fixtures.filler(256, seed=3)
        fixtures.write(os.path.join(a, "track.wav"), payload)
        fixtures.write(os.path.join(b, "track.wav"), payload)
        fixtures.write(os.path.join(a, ".DS_Store"), b"finder noise")

        self.assertEqual(prove_trees(a, b).result, EQUAL)

    def test_symlink_is_not_followed_into_another_tree(self) -> None:
        a = self.path("a")
        b = self.path("b")
        outside = self.path("outside")
        payload = fixtures.filler(256, seed=4)
        fixtures.write(os.path.join(a, "track.wav"), payload)
        fixtures.write(os.path.join(b, "track.wav"), payload)
        fixtures.write(os.path.join(outside, "secret.wav"), fixtures.filler(999))
        os.symlink(outside, os.path.join(a, "link"))

        self.assertEqual(prove_trees(a, b).result, EQUAL)


class TestFiles(ProveCase):
    def test_hardlinked_paths_are_equal_by_inode(self) -> None:
        first, second = fixtures.hardlink_pair(self.path("cache"), size=4096)

        verdict = prove_files(first, second)

        self.assertEqual(verdict.result, EQUAL)
        self.assertEqual(verdict.method, "same inode")

    def test_same_size_different_bytes_is_different(self) -> None:
        a = fixtures.write(self.path("a.bin"), fixtures.filler(8192, seed=1))
        b = fixtures.write(self.path("b.bin"), fixtures.filler(8192, seed=2))

        self.assertEqual(os.path.getsize(a), os.path.getsize(b))

        verdict = prove_files(a, b)

        self.assertEqual(verdict.result, DIFFERENT)
        self.assertIsNone(verdict.warrant)

    def test_identical_bytes_are_equal(self) -> None:
        payload = fixtures.filler(200000, seed=8)
        a = fixtures.write(self.path("a.bin"), payload)
        b = fixtures.write(self.path("b.bin"), payload)

        verdict = prove_files(a, b)

        self.assertEqual(verdict.result, EQUAL)
        self.assertEqual(verdict.method, "full hash")

    def test_differing_sizes_short_circuit(self) -> None:
        a = fixtures.write(self.path("a.bin"), fixtures.filler(100))
        b = fixtures.write(self.path("b.bin"), fixtures.filler(200))

        self.assertEqual(prove_files(a, b).method, "size")

    def test_tail_difference_is_caught(self) -> None:
        """Two large files agreeing everywhere except the final bytes."""
        payload = fixtures.filler(400000, seed=12)
        a = fixtures.write(self.path("a.bin"), payload)
        b = fixtures.write(self.path("b.bin"), payload[:-1] + b"\x00")

        self.assertEqual(prove_files(a, b).result, DIFFERENT)


class TestArchives(ProveCase):
    def _zip(self, name, files, dir_entries=()):
        target = self.path(name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zipfile.ZipFile(target, "w") as archive:
            for entry in dir_entries:
                archive.writestr(entry, b"")
            for entry, payload in files.items():
                archive.writestr(entry, payload)
        return target

    def test_zip_entry_count_does_not_decide_completeness(self) -> None:
        """The Brazilian Phonk trap: 1201 entries against 1137 files on disk.

        The gap was entirely directory entries. A count comparison reads a
        complete extraction as incomplete.
        """
        payloads = {
            "pack/a.wav": fixtures.filler(1024, seed=1),
            "pack/b.wav": fixtures.filler(1024, seed=2),
        }
        archive = self._zip(
            "pack.zip", payloads, dir_entries=("pack/", "pack/empty_sub/")
        )

        with zipfile.ZipFile(archive) as handle:
            raw_members = len(handle.infolist())
        files_only = archive_entries(archive)

        self.assertEqual(raw_members, 4, "the zip really does hold 4 members")
        self.assertEqual(
            len(files_only), 2, "directory entries are not content and must be dropped"
        )

        extracted = self.path("extracted")
        for name, payload in payloads.items():
            fixtures.write(os.path.join(extracted, os.path.basename(name)), payload)

        verdict = prove_archive_against_dir(archive, extracted)

        self.assertIn(verdict.result, (EQUAL, A_SUBSET))
        self.assertEqual(verdict.warrant, "proven_identical")
        self.assertEqual(verdict.redundant, archive)

    def test_basename_fallback_when_nest_depth_differs(self) -> None:
        """The Los Alamos shape: the folder nests the files deeper than the zip."""
        payloads = {
            "pack/a.jpg": fixtures.filler(512, seed=3),
            "pack/b.jpg": fixtures.filler(512, seed=4),
        }
        archive = self._zip("shots.zip", payloads)

        extracted = self.path("shots")
        fixtures.write(os.path.join(extracted, "finals", "a.jpg"), payloads["pack/a.jpg"])
        fixtures.write(os.path.join(extracted, "lowres", "b.jpg"), payloads["pack/b.jpg"])

        verdict = prove_archive_against_dir(archive, extracted)

        self.assertEqual(verdict.evidence["normalization"], "basename multiset")
        self.assertIn(verdict.result, (EQUAL, A_SUBSET))
        self.assertEqual(verdict.warrant, "proven_identical")

    def test_incomplete_extraction_is_detected_and_yields_no_warrant(self) -> None:
        payloads = {
            "pack/a.wav": fixtures.filler(512, seed=5),
            "pack/missing.wav": fixtures.filler(512, seed=6),
        }
        archive = self._zip("pack.zip", payloads)

        extracted = self.path("extracted")
        fixtures.write(os.path.join(extracted, "a.wav"), payloads["pack/a.wav"])

        verdict = prove_archive_against_dir(archive, extracted)

        self.assertEqual(verdict.result, DIFFERENT)
        self.assertIsNone(verdict.warrant)
        self.assertEqual(verdict.evidence["missing_count"], 1)

    def test_matching_names_with_corrupt_bytes_are_different(self) -> None:
        """Names line up, CRC32 does not. The names were never the evidence."""
        payloads = {"pack/a.wav": fixtures.filler(2048, seed=7)}
        archive = self._zip("pack.zip", payloads)

        extracted = self.path("extracted")
        fixtures.write(os.path.join(extracted, "a.wav"), fixtures.filler(2048, seed=99))

        verdict = prove_archive_against_dir(archive, extracted)

        self.assertEqual(verdict.result, DIFFERENT)
        self.assertEqual(verdict.strength, CHECKSUM)
        self.assertIsNone(verdict.warrant)

    def test_tar_comparison_is_size_only_and_never_warrants_a_delete(self) -> None:
        """tar stores no content checksum, so the bytes were never verified.

        The verdict may read EQUAL and it still must not authorize a deletion.
        This is the equal-size-is-not-equal-content rule, at the type level.
        """
        payload = fixtures.filler(1024, seed=8)
        source = self.path("src")
        fixtures.write(os.path.join(source, "a.wav"), payload)
        archive = self.path("pack.tar")
        with tarfile.open(archive, "w") as handle:
            handle.add(os.path.join(source, "a.wav"), arcname="pack/a.wav")

        extracted = self.path("extracted")
        fixtures.write(os.path.join(extracted, "a.wav"), payload)

        verdict = prove_archive_against_dir(archive, extracted)

        self.assertEqual(verdict.result, EQUAL)
        self.assertEqual(verdict.strength, SIZE_ONLY)
        self.assertFalse(verdict.proven)
        self.assertIsNone(
            verdict.warrant,
            "a size-only comparison must never authorize a deletion",
        )
        self.assertIn("NOT grounds for deletion", verdict.describe())


class TestDispatch(ProveCase):
    def test_dir_against_dir_uses_the_tree_comparator(self) -> None:
        big, small = fixtures.subset_tree(self.tmp)
        self.assertEqual(prove(big, small).result, B_SUBSET)

    def test_archive_first_argument_is_routed(self) -> None:
        payload = fixtures.filler(256, seed=2)
        archive = self.path("p.zip")
        with zipfile.ZipFile(archive, "w") as handle:
            handle.writestr("p/a.bin", payload)
        extracted = self.path("out")
        fixtures.write(os.path.join(extracted, "a.bin"), payload)

        self.assertIn(prove(archive, extracted).result, (EQUAL, A_SUBSET))

    def test_archive_second_argument_mirrors_the_verdict(self) -> None:
        payload = fixtures.filler(256, seed=2)
        archive = self.path("p.zip")
        with zipfile.ZipFile(archive, "w") as handle:
            handle.writestr("p/a.bin", payload)
        extracted = self.path("out")
        fixtures.write(os.path.join(extracted, "a.bin"), payload)
        fixtures.write(os.path.join(extracted, "extra.bin"), fixtures.filler(16))

        forward = prove(archive, extracted)
        mirrored = prove(extracted, archive)

        self.assertEqual(forward.result, A_SUBSET)
        self.assertEqual(mirrored.result, B_SUBSET)
        self.assertEqual(mirrored.redundant, archive)

    def test_file_against_directory_is_not_comparable(self) -> None:
        plain = fixtures.write(self.path("a.bin"), b"not an archive at all")
        directory = self.path("d")
        os.makedirs(directory)

        verdict = prove(plain, directory)

        self.assertEqual(verdict.result, DIFFERENT)
        self.assertIsNone(verdict.warrant)


def _tree_bytes(root: str) -> int:
    total = 0
    for current, _dirs, files in os.walk(root):
        for name in files:
            total += os.path.getsize(os.path.join(current, name))
    return total


if __name__ == "__main__":
    unittest.main()
