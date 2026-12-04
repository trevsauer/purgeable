"""Tests for the refusal layer.

Every test here asserts that a guard FIRES on a known-bad input. A guard that
never fires and a guard that cannot fire are indistinguishable from the
outside, so proving the negative case is the whole point.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

import fixtures
from purgeable.guard import Guard, Refusal, load_never_globs
from purgeable.volume import Snapshot


def fake_git(status="", upstream=None, unpushed="", head=""):
    """Build a git_runner that answers the four queries the guard makes."""

    def runner(args, repo):
        if args[:2] == ["status", "--porcelain"]:
            return status
        if args[0] == "rev-parse":
            return upstream
        if args[:3] == ["log", "--oneline", "@{u}.."]:
            return unpushed
        if args[:3] == ["log", "--oneline", "-1"]:
            return head
        return None

    return runner


class GuardCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="purgeable-guard-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        # cwd deliberately outside the tree under test, so the ancestor rule
        # does not fire by accident and mask another rule.
        self.guard = Guard(home=self.home, cwd=os.path.join(self.tmp, "elsewhere"))
        os.makedirs(self.guard.cwd, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make(self, *parts) -> str:
        path = os.path.join(self.home, *parts)
        fixtures.write(os.path.join(path, "payload.bin"), fixtures.filler(512))
        return path

    def assertRefused(self, path, rule=None):
        refusal = self.guard.check(path)
        self.assertIsNotNone(refusal, "expected a refusal for %s" % path)
        if rule is not None:
            self.assertEqual(refusal.rule, rule, "wrong rule fired: %s" % refusal)
        return refusal


class TestSnapshotRefusals(GuardCase):
    def test_sealed_snapshot_is_refused(self) -> None:
        """The booted system snapshot. Deleting it breaks boot."""
        guard = Guard(booted_device="disk3s1s1", data_device="disk3s5")
        snap = Snapshot(
            uuid="8193AED8",
            name="com.apple.os.update-AAD61DF0",
            disk="disk3s1s1",
            purgeable=False,
            limits_container=True,
        )

        refusal = guard.check_snapshot(snap)

        self.assertIsNotNone(refusal)
        self.assertEqual(refusal.rule, "snapshot_pins_container")
        self.assertIn("breaks boot", refusal.reason)

    def test_snapshot_on_the_sealed_volume_is_refused(self) -> None:
        guard = Guard(booted_device="disk3s1s1", data_device="disk3s5")
        snap = Snapshot(
            uuid="A66C72C3",
            name="com.apple.os.update-C42E701B",
            disk="disk3s1s1",
            purgeable=False,
        )

        refusal = guard.check_snapshot(snap)

        self.assertEqual(refusal.rule, "snapshot_on_sealed_volume")
        self.assertIn("not a valid disk", refusal.reason)

    def test_non_purgeable_data_snapshot_is_refused(self) -> None:
        """On the right volume, but reclaims nothing."""
        guard = Guard(booted_device="disk3s1s1", data_device="disk3s5")
        snap = Snapshot(uuid="x", name="local.snap", disk="disk3s5", purgeable=False)

        refusal = guard.check_snapshot(snap)

        self.assertEqual(refusal.rule, "snapshot_not_purgeable")

    def test_purgeable_data_snapshot_is_allowed(self) -> None:
        """The control case. If this fails, the rules reject everything."""
        guard = Guard(booted_device="disk3s1s1", data_device="disk3s5")
        snap = Snapshot(uuid="x", name="local.snap", disk="disk3s5", purgeable=True)

        self.assertIsNone(guard.check_snapshot(snap))

    def test_all_three_real_snapshots_are_refused(self) -> None:
        """End to end against the captured 2026-12-03 output."""
        from purgeable.volume import list_snapshots

        guard = Guard(booted_device="disk3s1s1", data_device="disk3s5")
        snaps = list_snapshots("/", runner=lambda cmd: fixtures.DISKUTIL_SNAPSHOTS)

        refusals = [guard.check_snapshot(s) for s in snaps]

        self.assertEqual(len(refusals), 3)
        self.assertTrue(all(r is not None for r in refusals))


class TestGitRefusals(GuardCase):
    def test_dirty_git_repo_is_refused(self) -> None:
        repo = fixtures.git_repo(self.home)
        self.guard.git_runner = fake_git(status=" M src/main.py")

        refusal = self.assertRefused(os.path.join(repo, "src"), "dirty_git")
        self.assertIn("uncommitted", refusal.reason)

    def test_repo_with_commits_and_no_upstream_is_refused(self) -> None:
        """The Quantum Fold v4.1 loss: committed locally, never pushed, gone.

        `git log @{u}..` fails with no upstream, and an empty result reads as
        "nothing unpushed" -- the most dangerous possible misreading.
        """
        repo = fixtures.git_repo(self.home)
        self.guard.git_runner = fake_git(status="", upstream=None, head="c426bbd v4.1")

        refusal = self.assertRefused(os.path.join(repo, "src"), "dirty_git")
        self.assertIn("no configured upstream", refusal.reason)

    def test_repo_with_unpushed_commits_is_refused(self) -> None:
        repo = fixtures.git_repo(self.home)
        self.guard.git_runner = fake_git(
            status="", upstream="origin/main", unpushed="f35011e v4.2"
        )

        self.assertRefused(os.path.join(repo, "src"), "dirty_git")

    def test_clean_and_pushed_repo_is_allowed(self) -> None:
        """The control case: a repo whose work exists elsewhere."""
        repo = fixtures.git_repo(self.home)
        self.guard.git_runner = fake_git(
            status="", upstream="origin/main", unpushed="", head="f35011e v4.2"
        )

        self.assertIsNone(self.guard.check(os.path.join(repo, "src")))

    def test_empty_repo_with_no_commits_is_allowed(self) -> None:
        repo = fixtures.git_repo(self.home)
        self.guard.git_runner = fake_git(status="", upstream=None, head="")

        self.assertIsNone(self.guard.check(os.path.join(repo, "src")))


class TestPathRefusals(GuardCase):
    def test_system_root_is_refused(self) -> None:
        self.assertRefused("/System/Library", "system_root")

    def test_usr_local_is_allowed_as_an_exception(self) -> None:
        """/usr is sealed, but /usr/local is user-installed and reclaimable."""
        refusal = self.guard.check("/usr/local/Cellar/some-old-keg")
        # It should not be refused as a system root. It will be refused as
        # missing, which is a different rule and the correct one here.
        if refusal is not None:
            self.assertEqual(refusal.rule, "missing")

    def test_too_shallow_target_is_refused(self) -> None:
        refusal = self.assertRefused("/Users/someone")
        self.assertIn(refusal.rule, ("too_shallow", "missing"))

    def test_home_itself_is_refused(self) -> None:
        self.assertRefused(self.home, "ancestor")

    def test_ancestor_of_cwd_is_refused(self) -> None:
        guard = Guard(home=self.home, cwd=os.path.join(self.home, "project", "deep"))
        os.makedirs(guard.cwd, exist_ok=True)

        refusal = guard.check(os.path.join(self.home, "project"))

        self.assertIsNotNone(refusal)
        self.assertEqual(refusal.rule, "ancestor")

    def test_missing_path_is_refused(self) -> None:
        refusal = self.assertRefused(
            os.path.join(self.home, "a", "b", "gone"), "missing"
        )
        self.assertIn("stale", refusal.reason)

    def test_messages_library_is_refused(self) -> None:
        """28 GB on this machine and never a candidate."""
        path = self.make("Library", "Messages")
        self.assertRefused(path, "protected_user_data")

    def test_mail_and_keychains_are_refused(self) -> None:
        for suffix in ("Mail", "Keychains"):
            path = self.make("Library", suffix)
            self.assertRefused(path, "protected_user_data")

    def test_photos_library_is_refused_by_pattern(self) -> None:
        path = self.make("Pictures", "Photos Library.photoslibrary")
        self.assertRefused(path, "protected_user_data")

    def test_docker_named_volumes_are_refused(self) -> None:
        """Safe in August, destructive in November, both on real evidence."""
        path = self.make(
            "Library", "Containers", "com.docker.docker", "Data", "volumes"
        )
        refusal = self.assertRefused(path, "docker_durable")
        self.assertIn("does not come back", refusal.reason)

    def test_docker_vms_is_refused(self) -> None:
        path = self.make("Library", "Containers", "com.docker.docker", "Data", "vms")
        self.assertRefused(path, "docker_durable")

    def test_never_list_entry_is_refused(self) -> None:
        path = self.make("mixes", "keepers")
        self.guard.never_globs = [os.path.join(self.home, "mixes", "*")]

        self.assertRefused(path, "never_list")

    def test_never_list_ignores_comments_and_blanks(self) -> None:
        path = self.make("mixes", "keepers")
        self.guard.never_globs = ["# a comment", "", "   "]

        self.assertIsNone(self.guard.check(path))

    def test_ordinary_cache_directory_is_not_refused(self) -> None:
        """The control case. Without this, a bug that refuses everything passes."""
        path = self.make("Library", "Caches", "com.example.app")

        self.assertIsNone(self.guard.check(path))


class TestNeverListLoading(GuardCase):
    def test_missing_file_yields_no_globs(self) -> None:
        self.assertEqual(load_never_globs(os.path.join(self.tmp, "absent")), [])

    def test_lines_are_read_verbatim(self) -> None:
        target = os.path.join(self.tmp, "never")
        fixtures.write_text(target, "~/mixes/*\n# comment\n\n/Volumes/Archive/*\n")

        globs = load_never_globs(target)

        self.assertEqual(globs, ["~/mixes/*", "# comment", "", "/Volumes/Archive/*"])


if __name__ == "__main__":
    unittest.main()
