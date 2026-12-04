"""Prove, or refuse to prove, that one path's content is contained in another.

Four verdicts, never three. The missing fourth is what makes this safe:

    A == B      identical content
    A subset B  every byte of A is in B, and B has more
    B subset A  the mirror
    A != B      neither contains the other

Only `==` and `subset` produce a warrant, and a subset warrant names only the
subset side. That rule exists because of a real near-miss: a folder recorded
as "a duplicate" turned out to be a strict SUPERSET holding original work. A
three-verdict comparator that answers "same or different" cannot express that
case, so it gets it wrong in the one direction that destroys data.

The second rule is about strength. A comparison that only saw sizes never
produces a warrant, whatever its verdict. `~/vinyl-gift/04-masters` and
`04-masters-concept1-BACKUP` were both exactly 782 MB with a name that said
backup, and they held different tracklists in a different running order.
Equal size is not equal content, enforced here at the type level.
"""

from __future__ import annotations

import hashlib
import os
import tarfile
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

EQUAL = "A == B"
A_SUBSET = "A subset B"
B_SUBSET = "B subset A"
DIFFERENT = "A != B"

# How much of the comparison was actually verified.
CONTENT = "content"      # full byte hash
CHECKSUM = "checksum"    # stored CRC32 compared against computed CRC32
SIZE_ONLY = "size_only"  # names and sizes matched; bytes were never read

# Noise macOS sprinkles into any folder a user has opened in Finder. Present
# in one copy and absent in the other tells you nothing about the content.
DEFAULT_IGNORE = (".DS_Store", "Icon\r", ".localized")

_READ_CHUNK = 1024 * 1024
_QUICK_WINDOW = 64 * 1024


@dataclass
class Verdict:
    result: str
    method: str
    strength: str
    evidence: Dict[str, object] = field(default_factory=dict)
    # The path that may be deleted, when one exists. None for EQUAL, because
    # choosing which of two identical copies to keep is the caller's decision,
    # not this module's.
    redundant: Optional[str] = None

    @property
    def proven(self) -> bool:
        """True when the bytes, or a stored checksum of them, were compared."""
        return self.strength in (CONTENT, CHECKSUM)

    @property
    def warrant(self) -> Optional[str]:
        """The name of the check that authorizes deleting `redundant`.

        None whenever the comparison was too weak to justify a deletion, even
        if the verdict itself looks favourable.
        """
        if not self.proven:
            return None
        if self.result == EQUAL:
            return "proven_identical"
        if self.result in (A_SUBSET, B_SUBSET):
            return "proven_subset"
        return None

    def describe(self) -> str:
        if self.strength == SIZE_ONLY:
            caveat = " (names and sizes only -- bytes were never read, so " \
                     "this is NOT grounds for deletion)"
        else:
            caveat = ""
        return "%s by %s%s" % (self.result, self.method, caveat)


# ---------------------------------------------------------------------------
# hashing
# ---------------------------------------------------------------------------


def file_digest(path: str) -> str:
    digest = hashlib.blake2b(digest_size=32)
    with open(path, "rb") as handle:
        while True:
            block = handle.read(_READ_CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def quick_digest(path: str) -> str:
    """Size plus the first and last 64 KB. Cheap, and never trusted alone."""
    size = os.path.getsize(path)
    digest = hashlib.blake2b(digest_size=16)
    digest.update(str(size).encode("ascii"))
    with open(path, "rb") as handle:
        digest.update(handle.read(_QUICK_WINDOW))
        if size > _QUICK_WINDOW * 2:
            handle.seek(-_QUICK_WINDOW, os.SEEK_END)
            digest.update(handle.read(_QUICK_WINDOW))
    return digest.hexdigest()


def file_crc32(path: str) -> int:
    crc = 0
    with open(path, "rb") as handle:
        while True:
            block = handle.read(_READ_CHUNK)
            if not block:
                break
            crc = zlib.crc32(block, crc)
    return crc & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# files
# ---------------------------------------------------------------------------


def prove_files(a: str, b: str) -> Verdict:
    """Compare two regular files along a widening ladder of cost."""
    st_a = os.stat(a)
    st_b = os.stat(b)

    if (st_a.st_dev, st_a.st_ino) == (st_b.st_dev, st_b.st_ino):
        return Verdict(
            EQUAL,
            "same inode",
            CONTENT,
            {"dev": st_a.st_dev, "ino": st_a.st_ino},
            redundant=None,
        )

    if st_a.st_size != st_b.st_size:
        return Verdict(
            DIFFERENT,
            "size",
            CONTENT,
            {"size_a": st_a.st_size, "size_b": st_b.st_size},
        )

    if quick_digest(a) != quick_digest(b):
        return Verdict(
            DIFFERENT,
            "head and tail hash",
            CONTENT,
            {"size": st_a.st_size},
        )

    digest_a = file_digest(a)
    digest_b = file_digest(b)
    if digest_a != digest_b:
        return Verdict(
            DIFFERENT,
            "full hash",
            CONTENT,
            {"size": st_a.st_size, "blake2b_a": digest_a, "blake2b_b": digest_b},
        )

    return Verdict(
        EQUAL,
        "full hash",
        CONTENT,
        {"size": st_a.st_size, "blake2b": digest_a},
    )


# ---------------------------------------------------------------------------
# trees
# ---------------------------------------------------------------------------


def tree_index(root: str, ignore: Sequence[str] = DEFAULT_IGNORE) -> Dict[str, int]:
    """Map every regular file's path relative to `root` to its size.

    Symlinks are skipped rather than followed. A comparison that follows a
    symlink is comparing something other than the two trees it was asked about.
    """
    index = {}  # type: Dict[str, int]
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in ignore]
        for name in filenames:
            if name in ignore:
                continue
            full = os.path.join(current, name)
            if os.path.islink(full):
                continue
            try:
                index[os.path.relpath(full, root)] = os.path.getsize(full)
            except OSError:
                continue
    return index


def prove_trees(
    a: str, b: str, ignore: Sequence[str] = DEFAULT_IGNORE
) -> Verdict:
    index_a = tree_index(a, ignore)
    index_b = tree_index(b, ignore)
    names_a = set(index_a)
    names_b = set(index_b)
    shared = names_a & names_b

    mismatches = []  # type: List[str]
    for name in sorted(shared):
        if index_a[name] != index_b[name]:
            mismatches.append(name)
            continue
        if file_digest(os.path.join(a, name)) != file_digest(os.path.join(b, name)):
            mismatches.append(name)

    only_a = sorted(names_a - names_b)
    only_b = sorted(names_b - names_a)
    evidence = {
        "files_a": len(index_a),
        "files_b": len(index_b),
        "shared": len(shared),
        "only_in_a": only_a[:20],
        "only_in_b": only_b[:20],
        "only_in_a_count": len(only_a),
        "only_in_b_count": len(only_b),
        "content_mismatches": mismatches[:20],
        "content_mismatch_count": len(mismatches),
    }

    if mismatches:
        # A shared name whose bytes differ settles it, regardless of how the
        # name sets line up. This is the vinyl-gift case.
        return Verdict(DIFFERENT, "shared file content differs", CONTENT, evidence)

    if not only_a and not only_b:
        return Verdict(EQUAL, "name set and content hash", CONTENT, evidence)
    if not only_a:
        return Verdict(
            A_SUBSET, "name set and content hash", CONTENT, evidence, redundant=a
        )
    if not only_b:
        return Verdict(
            B_SUBSET, "name set and content hash", CONTENT, evidence, redundant=b
        )
    # Each side holds something the other does not. Neither can be deleted.
    return Verdict(DIFFERENT, "name sets diverge in both directions", CONTENT, evidence)


# ---------------------------------------------------------------------------
# archive against an extracted folder
# ---------------------------------------------------------------------------


@dataclass
class ArchiveEntry:
    name: str
    size: int
    crc: Optional[int] = None


def archive_entries(path: str) -> List[ArchiveEntry]:
    """Regular-file entries only. Directory entries are not content.

    Counting directory entries is how a complete extraction reads as an
    incomplete one: a zip reported "1201 files" against 1137 on disk, and the
    64-item gap was entirely directories.
    """
    entries = []  # type: List[ArchiveEntry]
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                entries.append(ArchiveEntry(info.filename, info.file_size, info.CRC))
        return entries
    try:
        with tarfile.open(path) as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                # tar stores no checksum of the member's content, so a tar
                # comparison can never rise above SIZE_ONLY strength.
                entries.append(ArchiveEntry(member.name, member.size, None))
    except (tarfile.TarError, OSError):
        return []
    return entries


def _strip_common_top(names: Iterable[str]) -> Tuple[List[str], Optional[str]]:
    """Remove a single shared top-level directory, if there is exactly one."""
    listed = list(names)
    if not listed:
        return listed, None
    tops = set()
    for name in listed:
        head = name.split("/", 1)
        if len(head) == 1:
            return listed, None
        tops.add(head[0])
    if len(tops) != 1:
        return listed, None
    top = tops.pop()
    return [name.split("/", 1)[1] for name in listed], top


def prove_archive_against_dir(
    archive_path: str, directory: str, ignore: Sequence[str] = DEFAULT_IGNORE
) -> Verdict:
    """Decide whether `directory` already holds everything in `archive_path`.

    Normalization matters more than it looks. Each side has its own nesting:
    the archive may wrap everything in one top-level folder, and the extracted
    copy may sit one level deeper on disk. Stripping one shared top level from
    each side independently handles the common case. When the depths still
    disagree, the comparison falls back to basename multisets and says so,
    because a verdict reached by a weaker normalization must be readable as
    such.
    """
    entries = [e for e in archive_entries(archive_path) if os.path.basename(e.name) not in ignore]
    if not entries:
        return Verdict(
            DIFFERENT,
            "archive unreadable or empty",
            SIZE_ONLY,
            {"archive": archive_path},
        )

    disk = tree_index(directory, ignore)

    archive_names, archive_top = _strip_common_top([e.name for e in entries])
    disk_names, disk_top = _strip_common_top(list(disk))

    by_norm_name = {}  # type: Dict[str, ArchiveEntry]
    for normalized, entry in zip(archive_names, entries):
        by_norm_name[normalized] = entry

    disk_by_norm = {}  # type: Dict[str, str]
    for normalized, original in zip(disk_names, list(disk)):
        disk_by_norm[normalized] = original

    method = "name set"
    missing = set(by_norm_name) - set(disk_by_norm)

    if missing:
        # Depths still disagree. Compare basenames instead and record that the
        # weaker normalization was the one that decided it.
        archive_base = _multiset(os.path.basename(n) for n in by_norm_name)
        disk_base = _multiset(os.path.basename(n) for n in disk_by_norm)
        if _covered(archive_base, disk_base):
            method = "basename multiset"
            missing = set()
            by_norm_name = {
                os.path.basename(k): v for k, v in by_norm_name.items()
            }
            disk_by_norm = {
                os.path.basename(k): v for k, v in disk_by_norm.items()
            }

    evidence = {
        "archive_entries": len(entries),
        "disk_files": len(disk),
        "archive_top": archive_top,
        "disk_top": disk_top,
        "normalization": method,
        "missing_from_disk": sorted(missing)[:20],
        "missing_count": len(missing),
    }

    if missing:
        return Verdict(
            DIFFERENT,
            method + " -- the extraction is incomplete",
            SIZE_ONLY,
            evidence,
        )

    # Every archive entry has a counterpart on disk. Now verify the bytes.
    strength = CHECKSUM
    mismatched = []  # type: List[str]
    for normalized, entry in by_norm_name.items():
        on_disk = os.path.join(directory, disk_by_norm[normalized])
        try:
            if os.path.getsize(on_disk) != entry.size:
                mismatched.append(normalized)
                continue
            if entry.crc is None:
                # tar: no stored checksum, so sizes are all we compared.
                strength = SIZE_ONLY
                continue
            if file_crc32(on_disk) != entry.crc:
                mismatched.append(normalized)
        except OSError:
            mismatched.append(normalized)

    evidence["content_mismatches"] = mismatched[:20]
    evidence["content_mismatch_count"] = len(mismatched)

    if mismatched:
        return Verdict(DIFFERENT, method + " and CRC32", CHECKSUM, evidence)

    extra_on_disk = set(disk_by_norm) - set(by_norm_name)
    evidence["extra_on_disk_count"] = len(extra_on_disk)

    label = method + (" and CRC32" if strength == CHECKSUM else " and size only")
    if extra_on_disk:
        # The folder holds everything in the archive and more, so the archive
        # is the redundant side.
        return Verdict(A_SUBSET, label, strength, evidence, redundant=archive_path)
    return Verdict(EQUAL, label, strength, evidence, redundant=archive_path)


def _multiset(items: Iterable[str]) -> Dict[str, int]:
    counts = {}  # type: Dict[str, int]
    for item in items:
        counts[item] = counts.get(item, 0) + 1
    return counts


def _covered(needle: Dict[str, int], haystack: Dict[str, int]) -> bool:
    for key, count in needle.items():
        if haystack.get(key, 0) < count:
            return False
    return True


# ---------------------------------------------------------------------------
# dispatch
# ---------------------------------------------------------------------------


def prove(a: str, b: str, ignore: Sequence[str] = DEFAULT_IGNORE) -> Verdict:
    """Compare two paths, picking the right comparison for their shapes."""
    a_is_dir = os.path.isdir(a)
    b_is_dir = os.path.isdir(b)

    if a_is_dir and b_is_dir:
        return prove_trees(a, b, ignore)
    if not a_is_dir and not b_is_dir:
        return prove_files(a, b)
    if not a_is_dir and b_is_dir and _looks_like_archive(a):
        return prove_archive_against_dir(a, b, ignore)
    if a_is_dir and not b_is_dir and _looks_like_archive(b):
        verdict = prove_archive_against_dir(b, a, ignore)
        return _mirror(verdict)
    return Verdict(
        DIFFERENT,
        "a file and a directory are not comparable",
        SIZE_ONLY,
        {"a_is_dir": a_is_dir, "b_is_dir": b_is_dir},
    )


def _looks_like_archive(path: str) -> bool:
    if zipfile.is_zipfile(path):
        return True
    try:
        return tarfile.is_tarfile(path)
    except (OSError, tarfile.TarError):
        return False


def _mirror(verdict: Verdict) -> Verdict:
    flipped = {A_SUBSET: B_SUBSET, B_SUBSET: A_SUBSET}
    return Verdict(
        flipped.get(verdict.result, verdict.result),
        verdict.method,
        verdict.strength,
        verdict.evidence,
        verdict.redundant,
    )
