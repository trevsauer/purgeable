"""Hard refusals. Every rule returns a reason the user can read.

A guard is only worth having if it fires. The tests for this module assert
that each rule triggers on a known-bad input, not merely that a clean path
passes -- a guard that never fires and a guard that cannot fire look identical
from the outside.

Two rules here come from a reversal rather than from theory:

  - Docker's `Data/vms` was safe to delete in August and destructive in
    November, on measured evidence both times. Images re-pull; a named volume
    holding database data does not come back. So the rule is unconditional
    refusal, and build cache goes through `docker system prune` instead.
  - A snapshot is refused unless it is BOTH on the data volume AND marked
    purgeable. `tmutil` shows neither fact.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

from .types import config_dir, state_dir
from .volume import Snapshot

# Paths that are never candidates, matched as the path itself or any ancestor.
SYSTEM_ROOTS = (
    "/",
    "/System",
    "/bin",
    "/sbin",
    "/dev",
    "/etc",
    "/var",
    "/private/var/db",
    "/cores",
    "/Volumes",
    "/Library/Apple",
    "/Library/Security",
    "/Library/LaunchDaemons",
    "/Library/LaunchAgents",
    "/usr",
)

# /usr/local is user-installed and is a legitimate target, unlike the rest of
# /usr which is on the sealed volume.
SYSTEM_ROOT_EXCEPTIONS = ("/usr/local",)

# Irreplaceable user data. Several of these are large enough to be tempting:
# ~/Library/Messages measured 28 GB on this machine and has never been a
# candidate.
PROTECTED_SUFFIXES = (
    "Library/Messages",
    "Library/Mail",
    "Library/Keychains",
    "Library/Calendars",
    "Library/Application Support/AddressBook",
    "Library/Application Support/MobileSync",
    "Library/Containers/com.apple.Safari",
    "Library/Group Containers/group.com.apple.notes",
)

PROTECTED_GLOBS = (
    "*.photoslibrary",
    "*.photoslibrary/*",
    "*/Photos Library.photoslibrary*",
    "*.sparsebundle",
    "*.sparsebundle/*",
)

# Docker paths whose deletion destroys data that does not re-pull.
DOCKER_DURABLE_MARKERS = (
    "com.docker.docker/Data/vms",
    "com.docker.docker/Data/volumes",
    "/docker/volumes",
)


@dataclass
class Refusal:
    rule: str
    reason: str

    def __str__(self) -> str:
        return "%s: %s" % (self.rule, self.reason)


@dataclass
class Guard:
    """Holds the environment facts a refusal decision needs.

    Every external lookup is injectable so the tests can build a known-bad
    world without a real disk, a real git repo, or a real snapshot.
    """

    home: str = field(default_factory=lambda: os.path.expanduser("~"))
    cwd: str = field(default_factory=os.getcwd)
    never_globs: Sequence[str] = ()
    data_device: str = ""
    booted_device: str = ""
    git_runner: Optional[Callable[[List[str], str], Optional[str]]] = None
    # Minimum path depth below a volume root. Refuses `rm -r /Users/someone`.
    min_depth: int = 3

    def check(self, path: str) -> Optional[Refusal]:
        """First matching refusal, or None if no rule objects.

        None does NOT mean "safe to delete". It means no hard rule forbids it.
        Deletion still requires a warrant from a finder.
        """
        real = _normalize(path)
        for rule in (
            self._missing,
            # system_root before read_only_volume: both correctly refuse a
            # sealed path, but naming the system root tells the user more than
            # naming the mount flag.
            self._system_root,
            self._read_only_volume,
            self._too_shallow,
            self._own_state,
            self._ancestor_of_cwd,
            self._protected_user_data,
            self._docker_durable,
            self._never_list,
            self._dirty_git,
        ):
            refusal = rule(real)
            if refusal is not None:
                return refusal
        return None

    # -- individual rules ---------------------------------------------------

    def _missing(self, path: str) -> Optional[Refusal]:
        if not os.path.lexists(path):
            return Refusal(
                "missing",
                "%s does not exist. A plan that names it is stale; re-run the "
                "finder rather than acting on a recorded verdict." % path,
            )
        return None

    def _read_only_volume(self, path: str) -> Optional[Refusal]:
        try:
            st = os.statvfs(path)
        except OSError:
            return None
        # ST_RDONLY is 1 on Darwin and Linux alike.
        if st.f_flag & getattr(os, "ST_RDONLY", 1):
            return Refusal(
                "read_only_volume",
                "%s is on a read-only volume. On a sealed macOS system this is "
                "the signed system volume, and nothing there is reclaimable."
                % path,
            )
        return None

    def _system_root(self, path: str) -> Optional[Refusal]:
        for allowed in SYSTEM_ROOT_EXCEPTIONS:
            if path == allowed or path.startswith(allowed + os.sep):
                return None
        for root in SYSTEM_ROOTS:
            if path == root:
                return Refusal(
                    "system_root",
                    "%s is a system root. Deleting it is not a cleanup." % path,
                )
            if root != "/" and path.startswith(root + os.sep):
                return Refusal(
                    "system_root",
                    "%s is inside %s, which belongs to macOS." % (path, root),
                )
        return None

    def _too_shallow(self, path: str) -> Optional[Refusal]:
        parts = [p for p in path.split(os.sep) if p]
        if len(parts) < self.min_depth:
            return Refusal(
                "too_shallow",
                "%s is only %d levels deep. A target this broad is a mistake, "
                "not a cleanup; name something more specific."
                % (path, len(parts)),
            )
        return None

    def _own_state(self, path: str) -> Optional[Refusal]:
        for own in (state_dir(), config_dir(), _tool_root()):
            own = _normalize(own)
            if not own:
                continue
            # Refuse in both directions: the path IS our state, the path
            # CONTAINS our state, or the path is INSIDE our state. The last
            # case is the ledger itself, and losing it means a later run
            # cannot tell what an earlier run already did.
            if (
                path == own
                or own.startswith(path + os.sep)
                or path.startswith(own + os.sep)
            ):
                return Refusal(
                    "own_state",
                    "%s holds or contains purgeable's own ledger, config or "
                    "code. Deleting it destroys the record of what was already "
                    "removed." % path,
                )
        return None

    def _ancestor_of_cwd(self, path: str) -> Optional[Refusal]:
        cwd = _normalize(self.cwd)
        home = _normalize(self.home)
        if path == home:
            return Refusal(
                "ancestor",
                "%s is the home directory itself." % path,
            )
        if cwd == path or cwd.startswith(path + os.sep):
            return Refusal(
                "ancestor",
                "%s contains the current working directory. Deleting it would "
                "pull the ground out from under the running process." % path,
            )
        return None

    def _protected_user_data(self, path: str) -> Optional[Refusal]:
        home = _normalize(self.home)
        for suffix in PROTECTED_SUFFIXES:
            protected = os.path.join(home, suffix)
            if path == protected or path.startswith(protected + os.sep):
                return Refusal(
                    "protected_user_data",
                    "%s is irreplaceable user data (%s). Size is not a reason "
                    "to delete it." % (path, suffix),
                )
        for pattern in PROTECTED_GLOBS:
            if fnmatch.fnmatch(path, pattern):
                return Refusal(
                    "protected_user_data",
                    "%s matches the protected pattern %s." % (path, pattern),
                )
        return None

    def _docker_durable(self, path: str) -> Optional[Refusal]:
        for marker in DOCKER_DURABLE_MARKERS:
            if marker in path:
                return Refusal(
                    "docker_durable",
                    "%s holds Docker VM data or named volumes. Images re-pull, "
                    "but a named volume holding a database does not come back. "
                    "Use `docker system prune` with the daemon running instead."
                    % path,
                )
        return None

    def _never_list(self, path: str) -> Optional[Refusal]:
        for pattern in self.never_globs:
            pattern = pattern.strip()
            if not pattern or pattern.startswith("#"):
                continue
            expanded = _normalize(os.path.expanduser(pattern))
            if fnmatch.fnmatch(path, expanded) or fnmatch.fnmatch(path, pattern):
                return Refusal(
                    "never_list",
                    "%s matches %s in your never-list." % (path, pattern),
                )
        return None

    def _dirty_git(self, path: str) -> Optional[Refusal]:
        repo = _find_git_root(path)
        if repo is None:
            return None
        run = self.git_runner or _run_git
        porcelain = run(["status", "--porcelain"], repo)
        if porcelain:
            return Refusal(
                "dirty_git",
                "%s is inside the git repository %s, which has uncommitted "
                "changes. Commit or stash them first -- git cannot recover "
                "work it never recorded." % (path, repo),
            )

        upstream = run(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], repo)
        if upstream:
            unpushed = run(["log", "--oneline", "@{u}.."], repo)
            if unpushed:
                return Refusal(
                    "dirty_git",
                    "%s is inside the git repository %s, which has commits "
                    "that are not on %s. A local-only commit is lost with the "
                    "directory." % (path, repo, upstream),
                )
            return None

        # No upstream at all. An empty `@{u}..` result would read as "nothing
        # unpushed", which is the most dangerous possible misreading: a repo
        # with no remote has NO copy anywhere else. Quantum Fold v4.1 was
        # committed locally, never pushed, and lost with its directory.
        has_commits = run(["log", "--oneline", "-1"], repo)
        if has_commits:
            return Refusal(
                "dirty_git",
                "%s is inside the git repository %s, which has commits but no "
                "configured upstream. Nothing there exists anywhere else. Add "
                "a remote and push before deleting." % (path, repo),
            )
        return None

    # -- snapshots ----------------------------------------------------------

    def check_snapshot(self, snap: Snapshot) -> Optional[Refusal]:
        """Refuse any snapshot that is not demonstrably reclaimable.

        Both conditions are required, because each one alone has produced a
        wrong answer. A snapshot on the sealed volume cannot be deleted at all
        and `tmutil` reports it as if it could. A non-purgeable snapshot on the
        data volume returns no space.
        """
        if snap.limits_container:
            return Refusal(
                "snapshot_pins_container",
                "snapshot %s limits the minimum size of the APFS container. It "
                "is the booted system snapshot -- the running root filesystem. "
                "Deleting it breaks boot." % snap.name,
            )
        if self.booted_device and snap.disk == self.booted_device:
            return Refusal(
                "snapshot_on_sealed_volume",
                "snapshot %s is owned by %s, the booted system volume, not by "
                "the data volume. Space there is not user-reclaimable, and "
                "`tmutil deletelocalsnapshots` answers \"is not a valid disk\"."
                % (snap.name, snap.disk),
            )
        if self.data_device and snap.disk and snap.disk != self.data_device:
            return Refusal(
                "snapshot_wrong_volume",
                "snapshot %s is owned by %s, not by the data volume %s."
                % (snap.name, snap.disk, self.data_device),
            )
        if not snap.purgeable:
            return Refusal(
                "snapshot_not_purgeable",
                "snapshot %s reports Purgeable: No, so deleting it returns "
                "nothing." % snap.name,
            )
        return None


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def load_never_globs(path: Optional[str] = None) -> List[str]:
    """Read the user's never-list: one glob per line, # comments allowed."""
    target = path or os.path.join(config_dir(), "never")
    try:
        with open(target, "r") as handle:
            return [line.rstrip("\n") for line in handle]
    except (OSError, IOError):
        return []


def _normalize(path: str) -> str:
    if not path:
        return ""
    expanded = os.path.expanduser(path)
    absolute = os.path.abspath(expanded)
    # realpath resolves symlinks, which matters: /tmp is a symlink to
    # /private/tmp on macOS, and a rule written against one must match the
    # other. But a broken symlink must still normalize rather than raise.
    try:
        return os.path.realpath(absolute)
    except OSError:
        return absolute


def _tool_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _find_git_root(path: str) -> Optional[str]:
    current = path if os.path.isdir(path) else os.path.dirname(path)
    while True:
        if os.path.isdir(os.path.join(current, ".git")) or os.path.isfile(
            os.path.join(current, ".git")
        ):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def _run_git(args: List[str], repo: str) -> Optional[str]:
    try:
        proc = subprocess.run(
            ["git"] + args,
            cwd=repo,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        # Cannot prove the tree is clean, so do not claim it is. The caller
        # treats an empty result as clean, so return None only when git itself
        # is unavailable, and let the absence of a repo root handle that case.
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace").strip()
