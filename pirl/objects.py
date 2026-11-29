"""Content-addressed object store: reference scan and garbage collection.

Blobs are named ``sha256 -> <hash>.txt`` and are immutable. A blob is alive if
any session on the workspace mentions its hash -- either in an ``offload``
event (new) or inside a rendered ``[COMPRESSED ... sha256:<hash>]`` message
(legacy). Everything else is an orphan from an old view decision and can be
collected.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict

CONFIG_DIR_NAME = ".pirl"
SESSIONS_DIR_NAME = "sessions"
OBJECTS_DIR_NAME = "objects"

_REFERENCE_RE = re.compile(r"sha256:([0-9a-f]{64})")


def objects_dir(workspace: str | Path) -> Path:
    return Path(workspace) / CONFIG_DIR_NAME / OBJECTS_DIR_NAME


def sessions_dir(workspace: str | Path) -> Path:
    return Path(workspace) / CONFIG_DIR_NAME / SESSIONS_DIR_NAME


def referenced_hashes(workspace: str | Path) -> set[str]:
    """Every object hash mentioned by any session journal in the workspace."""
    refs: set[str] = set()
    root = sessions_dir(workspace)
    if not root.is_dir():
        return refs
    for path in sorted(root.glob("*.jsonl")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        refs.update(_REFERENCE_RE.findall(text))
    return refs


def collect_garbage(workspace: str | Path, *, apply: bool = False) -> Dict[str, Any]:
    """Report (and optionally delete) blobs no session refers to."""
    root = objects_dir(workspace)
    if not root.is_dir():
        return {
            "objects": 0, "referenced": 0, "orphans": 0,
            "removed": 0, "orphanBytes": 0, "apply": bool(apply),
        }
    refs = referenced_hashes(workspace)
    blobs = sorted(root.glob("*.txt"))
    orphans = [path for path in blobs if path.stem not in refs]
    removed = 0
    orphan_bytes = 0
    for path in orphans:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        orphan_bytes += size
        if apply:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return {
        "objects": len(blobs),
        "referenced": len(blobs) - len(orphans),
        "orphans": len(orphans),
        "removed": removed,
        "orphanBytes": orphan_bytes,
        "apply": bool(apply),
    }
