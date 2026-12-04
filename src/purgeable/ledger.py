"""An append-only record of everything this tool has ever deleted.

The ledger is what stops a second session from repeating a first session's
mistake. It records, per action, what was removed, which warrant authorized
it, and how many bytes the volume ACTUALLY gained -- not the estimate.

Append-only and one JSON object per line, so a crash mid-write costs at most
the last record, and so the file can be read by anything.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterator, List, Optional

from .types import state_dir


@dataclass
class Record:
    at: float
    path: str
    action: str
    mode: str
    warrant: Optional[str]
    finder: str
    tier: str
    apparent_bytes: int
    real_bytes: int
    # The measured df delta for this item. Zero for a Trash move, which is a
    # rename and frees nothing until the Trash is emptied.
    freed_bytes: int
    reason: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)
    restored_to: Optional[str] = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


def ledger_path(directory: Optional[str] = None) -> str:
    return os.path.join(directory or state_dir(), "ledger.jsonl")


def append(record: Record, directory: Optional[str] = None) -> str:
    path = ledger_path(directory)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as handle:
        handle.write(record.to_json() + "\n")
    return path


def read_all(directory: Optional[str] = None) -> List[Record]:
    path = ledger_path(directory)
    records = []  # type: List[Record]
    try:
        with open(path, "r") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except ValueError:
                    # One corrupt line must not hide every other record.
                    continue
                records.append(_from_dict(data))
    except (OSError, IOError):
        return []
    return records


def _from_dict(data: Dict[str, Any]) -> Record:
    return Record(
        at=float(data.get("at", 0.0)),
        path=str(data.get("path", "")),
        action=str(data.get("action", "")),
        mode=str(data.get("mode", "")),
        warrant=data.get("warrant"),
        finder=str(data.get("finder", "")),
        tier=str(data.get("tier", "")),
        apparent_bytes=int(data.get("apparent_bytes", 0)),
        real_bytes=int(data.get("real_bytes", 0)),
        freed_bytes=int(data.get("freed_bytes", 0)),
        reason=str(data.get("reason", "")),
        evidence=data.get("evidence") or {},
        restored_to=data.get("restored_to"),
    )


def total_freed(directory: Optional[str] = None) -> int:
    """Sum of MEASURED reclaim, which is the only number worth totalling."""
    return sum(r.freed_bytes for r in read_all(directory))


def already_acted_on(path: str, directory: Optional[str] = None) -> Optional[Record]:
    """The most recent record for a path, if this tool has touched it before."""
    match = None  # type: Optional[Record]
    for record in read_all(directory):
        if record.path == path:
            match = record
    return match
