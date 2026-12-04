"""APFS snapshots, reported with the two fields that decide the answer.

`tmutil listlocalsnapshots /` lists three names and looks like several GB of
leftovers waiting to be deleted. It shows neither the owning volume nor the
Purgeable field. Both were decisive: all three snapshots on the machine this
project came from sat on the sealed System volume, all read `Purgeable: No`,
and one was the booted root. `tmutil deletelocalsnapshots` answers "is not a
valid disk" for every one of them.

So the finder reports every snapshot, including the ones it refuses, with the
reason attached. A refusal the user can read is worth more than a list that
quietly omits what it skipped.
"""

from __future__ import annotations

from typing import List

from ..types import NEVER, REVIEW, Finding
from ..volume import booted_device, data_device, list_snapshots
from . import Context

NAME = "snapshots"


def find(context: Context) -> List[Finding]:
    runner = context.snapshot_runner
    device_lookup = context.device_runner

    guard = context.guard
    if not guard.data_device:
        guard.data_device = data_device(runner=device_lookup)
    if not guard.booted_device:
        guard.booted_device = booted_device(runner=device_lookup)

    findings = []  # type: List[Finding]
    for snap in list_snapshots("/", runner=runner):
        refusal = guard.check_snapshot(snap)
        evidence = {
            "snapshot_uuid": snap.uuid,
            "owning_disk": snap.disk,
            "purgeable": snap.purgeable,
            "xid": snap.xid,
            "limits_container": snap.limits_container,
            "data_device": guard.data_device,
            "booted_device": guard.booted_device,
            "tmutil_caveat": (
                "tmutil shows neither the owning volume nor the Purgeable "
                "field; diskutil apfs listSnapshots is the source here"
            ),
        }

        if refusal is not None:
            findings.append(
                Finding(
                    path="snapshot:%s" % snap.name,
                    tier=NEVER,
                    warrant=None,
                    refusal=str(refusal),
                    evidence=evidence,
                    finder=NAME,
                )
            )
            continue

        findings.append(
            Finding(
                path="snapshot:%s" % snap.name,
                tier=REVIEW,
                warrant="purgeable_data_snapshot",
                evidence=evidence,
                rebuild_cost=(
                    "a deleted snapshot cannot be restored; you lose the "
                    "ability to roll back to that point"
                ),
                finder=NAME,
            )
        )
    return findings
