"""Tests for the six finders.

Each finder gets the trap it exists to survive, plus a control case. The
recurring assertion is about `warrant`: a finding may be large, old and
obviously tempting, and still carry no authorization.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest
import zipfile

import fixtures
from purgeable.finders import Context, run
from purgeable.finders import archives as archives_finder
from purgeable.finders import coldcache, dupes, installers, snapshots, sprawl
from purgeable.guard import Guard
from purgeable.types import NEVER, REVIEW, SAFE

DAY = 86400.0


class FinderCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="purgeable-find-")
        self.now = time.time()
        self.context = Context(
            roots=[self.tmp],
            guard=Guard(home=self.tmp, cwd=os.path.join(self.tmp, "_cwd")),
            min_bytes=1000,
            min_family=3,
            now=self.now,
        )
        os.makedirs(self.context.guard.cwd, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts) -> str:
        return os.path.join(self.tmp, *parts)

    def age(self, path: str, days: float) -> None:
        when = self.now - days * DAY
        for current, dirs, files in os.walk(path):
            for name in files:
                os.utime(os.path.join(current, name), (when, when))
        os.utime(path, (when, when))

    def by_path(self, findings):
        return {f.path: f for f in findings}


class TestColdCache(FinderCase):
    def _spec(self, path, per_child=False):
        return coldcache.CacheSpec(path, "test cache", "re-downloads", per_child)

    def test_a_cold_cache_is_safe_and_states_its_rebuild_cost(self) -> None:
        cache = self.path("cache", "models")
        fixtures.write(os.path.join(cache, "weights.bin"), fixtures.filler(40000))
        self.age(cache, 120)

        original = coldcache.CACHES
        coldcache.CACHES = (self._spec(cache),)
        try:
            findings = coldcache.find(self.context)
        finally:
            coldcache.CACHES = original

        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding.tier, SAFE)
        self.assertEqual(finding.warrant, "regenerable_cache")
        self.assertIn("re-downloads", finding.rebuild_cost)
        self.assertGreater(finding.evidence["age_days"], 100)

    def test_a_warm_cache_is_review_with_no_warrant(self) -> None:
        """demucs-mlx survived a cleanup because the work using it was live."""
        cache = self.path("cache", "demucs-mlx")
        fixtures.write(os.path.join(cache, "model.bin"), fixtures.filler(40000))
        self.age(cache, 2)

        original = coldcache.CACHES
        coldcache.CACHES = (self._spec(cache),)
        try:
            findings = coldcache.find(self.context)
        finally:
            coldcache.CACHES = original

        self.assertEqual(findings[0].tier, REVIEW)
        self.assertIsNone(findings[0].warrant)
        self.assertIn("inside the", findings[0].evidence["why_not_safe"])

    def test_the_mtime_caveat_is_always_recorded(self) -> None:
        """mtime says when it was written, not when it was last read."""
        cache = self.path("cache", "models")
        fixtures.write(os.path.join(cache, "w.bin"), fixtures.filler(40000))
        self.age(cache, 200)

        original = coldcache.CACHES
        coldcache.CACHES = (self._spec(cache),)
        try:
            finding = coldcache.find(self.context)[0]
        finally:
            coldcache.CACHES = original

        self.assertIn("not when it was last read", finding.evidence["mtime_caveat"])

    def test_per_child_ages_each_model_separately(self) -> None:
        """One warm model must not keep six cold ones alive, or vice versa."""
        hub = self.path("hub")
        for name, days in (("cold-a", 120), ("cold-b", 150), ("warm", 1)):
            child = os.path.join(hub, name)
            fixtures.write(os.path.join(child, "w.bin"), fixtures.filler(40000))
            self.age(child, days)

        original = coldcache.CACHES
        coldcache.CACHES = (self._spec(hub, per_child=True),)
        try:
            findings = self.by_path(coldcache.find(self.context))
        finally:
            coldcache.CACHES = original

        self.assertEqual(findings[os.path.join(hub, "cold-a")].tier, SAFE)
        self.assertEqual(findings[os.path.join(hub, "cold-b")].tier, SAFE)
        self.assertEqual(findings[os.path.join(hub, "warm")].tier, REVIEW)

    def test_a_tiny_cache_is_not_worth_the_risk(self) -> None:
        """The floor must exceed one filesystem block to mean anything.

        `real` is block-granular: a 4-byte file occupies 4096 bytes. A floor
        set below the block size can never exclude anything.
        """
        cache = self.path("cache", "small")
        fixtures.write(os.path.join(cache, "x.bin"), b"tiny")
        self.age(cache, 400)
        self.context.min_bytes = 1024 * 1024

        original = coldcache.CACHES
        coldcache.CACHES = (self._spec(cache),)
        try:
            self.assertEqual(coldcache.find(self.context), [])
        finally:
            coldcache.CACHES = original


class TestSprawl(FinderCase):
    def _family(self, parent, stem, versions, ext=".wav", size=20000):
        for version in versions:
            path = os.path.join(parent, "%s-v%d%s" % (stem, version, ext))
            fixtures.write(path, fixtures.filler(size, seed=version))
            when = self.now - (100 - version) * DAY
            os.utime(path, (when, when))

    def test_a_version_family_keeps_only_the_newest(self) -> None:
        """62 hesback-v* files at 16 GB; only v30-barlock was worth keeping."""
        parent = self.path("mixes")
        os.makedirs(parent)
        self._family(parent, "hesback", [8, 11, 15, 17, 19, 22, 23, 30])

        findings = [f for f in sprawl.find(self.context) if f.finder == sprawl.NAME]
        proposed = sorted(os.path.basename(f.path) for f in findings)

        self.assertNotIn("hesback-v30.wav", proposed)
        self.assertIn("hesback-v8.wav", proposed)
        self.assertEqual(len(proposed), 7)

    def test_sprawl_findings_are_always_review_never_safe(self) -> None:
        """These are the user's own renders. The tool cannot know which matters."""
        parent = self.path("mixes")
        os.makedirs(parent)
        self._family(parent, "hesback", [1, 2, 3, 4])

        findings = [f for f in sprawl.find(self.context) if f.evidence.get("family_stem")]

        self.assertTrue(findings)
        self.assertTrue(all(f.tier == REVIEW for f in findings))
        self.assertTrue(all(f.warrant == "superseded_version" for f in findings))

    def test_suffixed_versions_still_group(self) -> None:
        """hesback-v30-barlock must join the hesback family, not start its own."""
        parent = self.path("mixes")
        os.makedirs(parent)
        fixtures.write(os.path.join(parent, "hesback-v8-twodeck.wav"), fixtures.filler(20000, 1))
        fixtures.write(os.path.join(parent, "hesback-v23-onset.wav"), fixtures.filler(20000, 2))
        fixtures.write(os.path.join(parent, "hesback-v30-barlock.wav"), fixtures.filler(20000, 3))

        findings = [f for f in sprawl.find(self.context) if f.evidence.get("family_stem")]

        self.assertEqual(len(findings), 2)
        self.assertEqual(findings[0].evidence["family_size"], 3)
        self.assertEqual(findings[0].evidence["newest_version"], 30)

    def test_different_extensions_are_different_families(self) -> None:
        parent = self.path("mixes")
        os.makedirs(parent)
        self._family(parent, "hesback", [1, 2, 3], ext=".wav")
        self._family(parent, "hesback", [1, 2], ext=".json")

        findings = [f for f in sprawl.find(self.context) if f.evidence.get("family_stem")]
        extensions = {f.evidence["family_extension"] for f in findings}

        # Only the .wav family reaches min_family=3.
        self.assertEqual(extensions, {".wav"})

    def test_a_backup_name_with_different_content_gets_no_warrant(self) -> None:
        """The vinyl-gift case: same byte total, name says BACKUP, content differs."""
        parent = self.path("vinyl-gift")
        os.makedirs(parent)
        base = os.path.join(parent, "masters")
        claimed = os.path.join(parent, "masters-BACKUP")
        fixtures.write(os.path.join(base, "A1 Sultans.wav"), fixtures.filler(20000, 1))
        fixtures.write(os.path.join(claimed, "A1 Teardrops.wav"), fixtures.filler(20000, 2))

        findings = [
            f for f in sprawl.find_claimed_copies(self.context)
            if f.evidence.get("name_suffix")
        ]

        self.assertEqual(len(findings), 1)
        self.assertIsNone(findings[0].warrant, "the name claimed a copy; the bytes refuted it")
        self.assertIn("refutes it", findings[0].evidence["lesson"])

    def test_a_backup_name_with_identical_content_does_get_a_warrant(self) -> None:
        """The control case. Without it, the rule above could be vacuous."""
        parent = self.path("docs")
        os.makedirs(parent)
        base = os.path.join(parent, "report")
        claimed = os.path.join(parent, "report-BACKUP")
        payload = fixtures.filler(20000, seed=5)
        fixtures.write(os.path.join(base, "a.txt"), payload)
        fixtures.write(os.path.join(claimed, "a.txt"), payload)

        findings = [
            f for f in sprawl.find_claimed_copies(self.context)
            if f.evidence.get("name_suffix")
        ]

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].warrant, "proven_identical")
        self.assertEqual(findings[0].path, claimed)

    def test_a_family_below_the_size_floor_is_ignored(self) -> None:
        """`real` is block-granular, so the floor must exceed a block."""
        parent = self.path("tiny")
        os.makedirs(parent)
        self._family(parent, "note", [1, 2, 3], size=10)
        self.context.min_bytes = 1024 * 1024

        self.assertEqual(
            [f for f in sprawl.find(self.context) if f.evidence.get("family_stem")], []
        )


class TestArchives(FinderCase):
    def _zip(self, name, payloads, dir_entries=()):
        target = self.path(name)
        with zipfile.ZipFile(target, "w") as archive:
            for entry in dir_entries:
                archive.writestr(entry, b"")
            for entry, payload in payloads.items():
                archive.writestr(entry, payload)
        return target

    def test_a_fully_extracted_archive_gets_a_warrant(self) -> None:
        payloads = {
            "pack/a.wav": fixtures.filler(20000, 1),
            "pack/b.wav": fixtures.filler(20000, 2),
        }
        archive = self._zip("pack.zip", payloads, dir_entries=("pack/", "pack/sub/"))
        extracted = self.path("pack")
        for name, payload in payloads.items():
            fixtures.write(os.path.join(extracted, os.path.basename(name)), payload)

        findings = archives_finder.find(self.context)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].path, archive)
        self.assertEqual(findings[0].warrant, "proven_identical")

    def test_entry_counts_are_never_the_evidence(self) -> None:
        """A zip listing counts directories; the folder on disk does not."""
        payloads = {"pack/a.wav": fixtures.filler(20000, 1)}
        self._zip("pack.zip", payloads, dir_entries=("pack/", "pack/x/", "pack/y/"))
        extracted = self.path("pack")
        fixtures.write(os.path.join(extracted, "a.wav"), payloads["pack/a.wav"])

        finding = archives_finder.find(self.context)[0]

        self.assertEqual(finding.warrant, "proven_identical")
        self.assertIn("entry counts are not compared", finding.evidence["counting_caveat"])

    def test_an_incomplete_extraction_gets_no_warrant(self) -> None:
        payloads = {
            "pack/a.wav": fixtures.filler(20000, 1),
            "pack/missing.wav": fixtures.filler(20000, 2),
        }
        self._zip("pack.zip", payloads)
        extracted = self.path("pack")
        fixtures.write(os.path.join(extracted, "a.wav"), payloads["pack/a.wav"])

        finding = archives_finder.find(self.context)[0]

        self.assertIsNone(finding.warrant)
        self.assertEqual(finding.evidence["missing_count"], 1)

    def test_an_archive_with_no_extracted_folder_is_not_reported(self) -> None:
        """An un-filed download is new content, not a duplicate.

        Four sample pack zips were absent from the sample library, so deleting
        them would have destroyed the only copy.
        """
        self._zip("Dropgun Samples - Vocal Phonk House.zip", {"p/a.wav": fixtures.filler(20000)})

        self.assertEqual(archives_finder.find(self.context), [])


class TestDupes(FinderCase):
    def test_equal_size_different_content_gets_no_warrant(self) -> None:
        parent = self.path("vinyl-gift")
        os.makedirs(parent)
        a, b = fixtures.equal_size_different_content(parent, size=20000)
        self.assertEqual(_tree_bytes(a), _tree_bytes(b))

        findings = dupes.find(self.context)

        self.assertTrue(findings)
        self.assertTrue(all(f.warrant is None for f in findings))
        self.assertIn("refute", findings[0].evidence["lesson"])

    def _related_subset(self, parent):
        """A superset and a related-name subset, the shape this finder targets."""
        os.makedirs(parent, exist_ok=True)
        big = os.path.join(parent, "render")
        small = os.path.join(parent, "render-partial")
        shared_a = fixtures.filler(20000, seed=11)
        shared_b = fixtures.filler(20000, seed=12)
        fixtures.write(os.path.join(big, "a.bin"), shared_a)
        fixtures.write(os.path.join(big, "n", "b.bin"), shared_b)
        fixtures.write(os.path.join(big, "only_in_big.als"), fixtures.filler(20000, 13))
        fixtures.write(os.path.join(small, "a.bin"), shared_a)
        fixtures.write(os.path.join(small, "n", "b.bin"), shared_b)
        return big, small

    def test_a_proven_subset_is_the_side_proposed(self) -> None:
        big, small = self._related_subset(self.path("projects"))

        findings = [f for f in dupes.find(self.context) if f.warrant]

        self.assertTrue(findings)
        self.assertEqual(findings[0].path, small)
        self.assertEqual(findings[0].warrant, "proven_subset")

    def test_the_superset_is_never_proposed(self) -> None:
        """PRESETGROUND was called a duplicate and held original .als work."""
        big, small = self._related_subset(self.path("projects"))

        proposed = {f.path for f in dupes.find(self.context) if f.warrant}

        self.assertNotIn(big, proposed)

    def test_known_limit_unrelated_names_of_different_sizes_are_not_compared(self) -> None:
        """Recorded, not hidden. This finder is not a whole-volume deduper.

        Candidates come from related names or identical measured sizes.
        A subset whose name resembles nothing and whose size differs is NOT
        found. Hashing every file on a 926 GB disk to catch it would cost
        hours and surface mostly noise, so the gap is a deliberate trade.
        """
        parent = self.path("unrelated")
        os.makedirs(parent)
        big, small = fixtures.subset_tree(parent, size=20000)

        self.assertNotEqual(os.path.basename(big), os.path.basename(small))
        self.assertEqual([f for f in dupes.find(self.context) if f.warrant], [])


class TestInstallers(FinderCase):
    def test_a_dmg_whose_product_is_installed_gets_a_warrant(self) -> None:
        fixtures.write(self.path("plug_ins", "UAD-v11.2.0-Mac.dmg"), fixtures.filler(40000))
        apps = self.path("Applications")
        os.makedirs(os.path.join(apps, "UAD.app"), exist_ok=True)

        original = installers.INSTALL_ROOTS
        installers.INSTALL_ROOTS = (apps,)
        try:
            findings = installers.find(self.context)
        finally:
            installers.INSTALL_ROOTS = original

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].warrant, "installer_whose_product_is_installed")
        self.assertIn("UAD.app", findings[0].evidence["installed_at"])

    def test_age_alone_is_not_evidence(self) -> None:
        """A 2024 installer with nothing installed to match gets no warrant."""
        target = self.path("plug_ins", "SomeVendor-v3.0-Mac.dmg")
        fixtures.write(target, fixtures.filler(40000))
        self.age(os.path.dirname(target), 900)
        apps = self.path("Applications")
        os.makedirs(apps, exist_ok=True)

        original = installers.INSTALL_ROOTS
        installers.INSTALL_ROOTS = (apps,)
        try:
            finding = installers.find(self.context)[0]
        finally:
            installers.INSTALL_ROOTS = original

        self.assertIsNone(finding.warrant)
        self.assertIn("Age alone is not evidence", finding.evidence["why_no_warrant"])

    def test_product_token_strips_version_and_platform_noise(self) -> None:
        self.assertEqual(installers.product_token("UAD-v11.2.0-Mac.dmg"), "UAD")
        self.assertEqual(installers.product_token("MicrosoftTeams.pkg"), "MicrosoftTeams")


class TestSnapshots(FinderCase):
    def _context(self):
        self.context.snapshot_runner = lambda cmd: fixtures.DISKUTIL_SNAPSHOTS
        self.context.guard.data_device = "disk3s5"
        self.context.guard.booted_device = "disk3s1s1"
        return self.context

    def test_all_three_real_snapshots_are_refused_with_a_reason(self) -> None:
        findings = snapshots.find(self._context())

        self.assertEqual(len(findings), 3)
        self.assertTrue(all(f.tier == NEVER for f in findings))
        self.assertTrue(all(f.refusal for f in findings))
        self.assertTrue(all(f.warrant is None for f in findings))

    def test_the_booted_snapshot_names_the_boot_risk(self) -> None:
        findings = snapshots.find(self._context())
        booted = [f for f in findings if "AAD61DF0" in f.path][0]

        self.assertIn("breaks boot", booted.refusal)

    def test_the_tmutil_caveat_is_recorded(self) -> None:
        finding = snapshots.find(self._context())[0]

        self.assertIn("tmutil shows neither", finding.evidence["tmutil_caveat"])

    def test_a_purgeable_data_snapshot_is_offered(self) -> None:
        """The control case. Without it the finder could refuse everything."""
        output = (
            "Snapshots for disk3s5 (1 found)\n"
            "|\n"
            "+-- 11111111-2222-3333-4444-555555555555\n"
            "    Name:        com.apple.TimeMachine.local\n"
            "    XID:         42\n"
            "    Purgeable:   Yes\n"
        )
        self.context.snapshot_runner = lambda cmd: output
        self.context.guard.data_device = "disk3s5"
        self.context.guard.booted_device = "disk3s1s1"

        findings = snapshots.find(self.context)

        self.assertEqual(findings[0].tier, REVIEW)
        self.assertEqual(findings[0].warrant, "purgeable_data_snapshot")
        self.assertIn("cannot be restored", findings[0].rebuild_cost)


class TestRegistry(FinderCase):
    def test_a_failing_finder_does_not_take_the_run_down(self) -> None:
        import purgeable.finders as registry

        class Exploding(object):
            NAME = "exploding"

            @staticmethod
            def find(context):
                raise RuntimeError("permission denied somewhere deep")

        original = registry.all_finders
        registry.all_finders = lambda: [Exploding]
        try:
            findings = run(self.context)
        finally:
            registry.all_finders = original

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].tier, NEVER)
        self.assertIn("finder_failed", findings[0].refusal)
        self.assertIn("permission denied", findings[0].refusal)

    def test_the_guard_is_applied_to_every_finding(self) -> None:
        """A finder must not be able to propose something the guard forbids."""
        protected = self.path("Library", "Messages")
        fixtures.write(os.path.join(protected, "chat.db"), fixtures.filler(40000))
        self.age(protected, 500)

        original = coldcache.CACHES
        coldcache.CACHES = (coldcache.CacheSpec(protected, "bogus", "nothing"),)
        try:
            finding = coldcache.find(self.context)[0]
        finally:
            coldcache.CACHES = original

        self.assertEqual(finding.tier, NEVER)
        self.assertIsNone(finding.warrant)
        self.assertIn("protected_user_data", finding.refusal)


def _tree_bytes(root: str) -> int:
    total = 0
    for current, _dirs, files in os.walk(root):
        for name in files:
            total += os.path.getsize(os.path.join(current, name))
    return total


if __name__ == "__main__":
    unittest.main()
