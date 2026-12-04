"""Installer images whose product is already installed.

A 7.7 GB `.dmg` from 2024 sitting on the Desktop is a strong candidate, and
"it is old" is not evidence. Age tells you nobody opened it; it does not tell
you the software is installed, and it does not tell you the vendor still
serves the download.

So a warrant here requires naming the installed artifact. The finder extracts
a product token from the filename and looks for a matching application or
plug-in on disk. When it finds one, the evidence names the exact path. When
it does not, the installer is still reported -- it may be the largest single
file on the volume -- but with no warrant and an explicit reason.
"""

from __future__ import annotations

import os
import re
from typing import List, Optional, Sequence, Tuple

from ..types import REVIEW, Finding, human
from . import Context, finding_for, usage_for

NAME = "installers"

INSTALLER_EXTENSIONS = (".dmg", ".pkg", ".mpkg", ".iso")

# Where an installed product tends to land.
INSTALL_ROOTS = (
    "/Applications",
    "~/Applications",
    "/Library/Audio/Plug-Ins/Components",
    "/Library/Audio/Plug-Ins/VST",
    "/Library/Audio/Plug-Ins/VST3",
    "/Library/Application Support",
)

# Strip the version and platform noise: "UAD-v11.2.0-Mac" -> "UAD".
_NOISE = re.compile(
    r"[-_. ]*(v?\d+[\d._]*|mac(os)?|osx|x64|arm64|universal|installer|setup"
    r"|final|full|retail)[-_. ]*",
    re.IGNORECASE,
)


def find(context: Context) -> List[Finding]:
    findings = []  # type: List[Finding]
    for root in context.expanded_roots():
        findings.extend(_examine(root, context))
    return findings


def _examine(parent: str, context: Context) -> List[Finding]:
    paths = _installer_paths(parent)
    findings = []  # type: List[Finding]
    for path in paths:
        usage = usage_for(path, context)
        if usage.real < context.min_bytes:
            continue

        token = product_token(os.path.basename(path))
        installed = _find_installed(token) if token else None
        age = context.age_days(usage.newest_mtime)

        evidence = {
            "product_token": token,
            "age_days": None if age is None else round(age, 1),
            "size": human(usage.real),
        }

        if installed:
            evidence["installed_at"] = installed
            findings.append(
                finding_for(
                    path,
                    context,
                    tier=REVIEW,
                    warrant="installer_whose_product_is_installed",
                    evidence=evidence,
                    rebuild_cost=(
                        "re-download from the vendor; check your account still "
                        "serves this version before deleting"
                    ),
                    finder=NAME,
                )
            )
            continue

        evidence["why_no_warrant"] = (
            "no installed product matched %r. Age alone is not evidence that "
            "software is installed." % (token or os.path.basename(path))
        )
        findings.append(
            finding_for(
                path,
                context,
                tier=REVIEW,
                warrant=None,
                evidence=evidence,
                finder=NAME,
            )
        )
    return findings


def _installer_paths(parent: str) -> List[str]:
    """Installers directly in `parent` or one level down."""
    found = []  # type: List[str]
    for directory in _one_level(parent):
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if entry.name.lower().endswith(INSTALLER_EXTENSIONS):
                found.append(entry.path)
    return found


def _one_level(parent: str) -> List[str]:
    out = [parent]
    try:
        for entry in sorted(os.scandir(parent), key=lambda e: e.name):
            try:
                if entry.is_dir(follow_symlinks=False):
                    out.append(entry.path)
            except OSError:
                continue
    except OSError:
        pass
    return out


def product_token(filename: str) -> Optional[str]:
    """The product name, with version and platform noise removed."""
    base = filename
    for ext in INSTALLER_EXTENSIONS:
        if base.lower().endswith(ext):
            base = base[: -len(ext)]
            break
    cleaned = _NOISE.sub(" ", base).strip(" -_.")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if len(cleaned) < 2:
        return None
    return cleaned


def _find_installed(token: str, roots: Optional[Sequence[str]] = None) -> Optional[str]:
    # Resolved at call time, not bound as a default, so the roots can be
    # redirected in a test without reaching into the function object.
    roots = roots if roots is not None else INSTALL_ROOTS
    needle = token.lower().replace(" ", "")
    if len(needle) < 2:
        return None
    for root in roots:
        path = os.path.abspath(os.path.expanduser(root))
        if not os.path.isdir(path):
            continue
        try:
            names = os.listdir(path)
        except OSError:
            continue
        for name in names:
            compact = os.path.splitext(name)[0].lower().replace(" ", "")
            if not compact:
                continue
            if compact.startswith(needle) or needle.startswith(compact):
                return os.path.join(path, name)
    return None
