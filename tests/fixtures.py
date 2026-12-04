"""Builders for a fake volume tree.

Each builder reproduces a case that misled a real cleanup session, so the
tests can assert the tool reaches the right verdict on the shape that fooled
a person.
"""

from __future__ import annotations

import os
import sys

# Allow `python3 -m unittest discover` from the repo root without installing.
_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)


def write(path: str, data: bytes) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def write_text(path: str, text: str) -> str:
    return write(path, text.encode("utf-8"))


def filler(size: int, seed: int = 0) -> bytes:
    """Deterministic incompressible-enough filler of an exact size."""
    chunk = bytes(bytearray((seed + i) % 256 for i in range(256)))
    reps = (size // len(chunk)) + 1
    return (chunk * reps)[:size]


def sparse_file(path: str, apparent: int) -> str:
    """A file claiming `apparent` bytes while occupying almost no blocks.

    This is the Docker.raw shape: 926 GB apparent against 30 GB real. A tool
    that sums st_size over a tree containing one of these reports a number
    larger than the volume.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.truncate(apparent)
    return path


def hardlink_pair(directory: str, size: int = 1024 * 256):
    """One set of blocks reachable by two paths.

    This is the uv cache case: `uv cache clean` reported 12.4 GiB removed while
    df moved 3 GB, because the wheels were hardlinked into 20 venvs.
    """
    os.makedirs(directory, exist_ok=True)
    first = os.path.join(directory, "original.bin")
    second = os.path.join(directory, "linked.bin")
    write(first, filler(size, seed=7))
    os.link(first, second)
    return first, second


def equal_size_different_content(parent: str, size: int = 4096):
    """Two trees with identical byte totals and different contents.

    ~/vinyl-gift/04-masters and 04-masters-concept1-BACKUP were both 782 MB.
    The name said backup and the size agreed. `diff -rq` showed a different
    tracklist AND a different running order. Equal size is not equal content.
    """
    a = os.path.join(parent, "masters")
    b = os.path.join(parent, "masters-concept1-BACKUP")
    write(os.path.join(a, "A1 Sultans of Swing (full).wav"), filler(size, seed=1))
    write(os.path.join(a, "A2 Salt & Pepper (Record Edit).wav"), filler(size, seed=2))
    write(os.path.join(b, "A1 Teardrops (full).wav"), filler(size, seed=3))
    write(os.path.join(b, "A2 Salt & Pepper (Record Edit).wav"), filler(size, seed=4))
    return a, b


def subset_tree(parent: str, size: int = 2048):
    """`small` is a strict subset of `big`, sharing identical content.

    The PRESETGROUND folder was recorded as "a duplicate" and was actually a
    strict superset holding Trev's own .als files. Only the subset side may
    ever be proposed for deletion.
    """
    big = os.path.join(parent, "big")
    small = os.path.join(parent, "small")
    shared_a = filler(size, seed=11)
    shared_b = filler(size, seed=12)
    write(os.path.join(big, "shared_a.bin"), shared_a)
    write(os.path.join(big, "nested", "shared_b.bin"), shared_b)
    write(os.path.join(big, "only_in_big.als"), filler(size, seed=13))
    write(os.path.join(small, "shared_a.bin"), shared_a)
    write(os.path.join(small, "nested", "shared_b.bin"), shared_b)
    return big, small


def git_repo(parent: str, name: str = "repo") -> str:
    """A directory that looks like a git work tree to _find_git_root.

    No real git invocation happens; the tests inject a fake runner so they can
    express "dirty", "clean and pushed" and "committed but never pushed"
    without creating three real repositories.
    """
    repo = os.path.join(parent, name)
    os.makedirs(os.path.join(repo, ".git"), exist_ok=True)
    write_text(os.path.join(repo, "src", "main.py"), "print('hi')\n")
    return repo


# Captured verbatim from `diskutil apfs listSnapshots /` on 2026-12-03, the
# output that showed tmutil had been hiding two decisive fields.
DISKUTIL_SNAPSHOTS = """Snapshots for disk3s1s1 (3 found)
|
+-- 8193AED8-7C2F-4923-892C-D28ACF8B24DB
|   Name:        com.apple.os.update-AAD61DF03944D7ECCF4925A8608C939B82777C3FD7B744DAE9A7F5E4CDF32B72
|   XID:         15244755
|   Purgeable:   No
|   NOTE:        This snapshot limits the minimum size of APFS Container disk3
|
+-- A66C72C3-58EE-40BA-876B-97DAA8035C9C
|   Name:        com.apple.os.update-C42E701BD6730A7A7A1BF3AF2897AD061E47324F36E7B2E2BB5F155D25E5269BF047DB970BB933C928A83E2C9F2312E1
|   XID:         19897067
|   Purgeable:   No
|
+-- 994F64ED-614E-4438-ABEF-C890FF682615
    Name:        com.apple.os.update-MSUPrepareUpdate
    XID:         19897089
    Purgeable:   No
"""

DF_DATA_VOLUME = """Filesystem   1024-blocks      Used Available Capacity  Mounted on
/dev/disk3s5   970950608 884000000  46000000      96%    /System/Volumes/Data
"""
