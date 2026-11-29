"""Workspace-scoped memory of the previous run (counteracts run-to-run amnesia).

One plaintext note per workspace (``<cwd>/.pirl/last-run.md``) records the last
run's outcome and answer. The next run injects it as an *appended prompt
section*, never spliced into the persona, so the stable prefix stays byte-stable.
"""

from __future__ import annotations

import os
from pathlib import Path

from ..locking import file_lock
from ..redaction import redact_text

CONFIG_DIR_NAME = ".pirl"
MEMORY_FILE_NAME = "last-run.md"


def memory_path(workspace: str | Path) -> Path:
    """Path of the workspace's last-run note."""
    return Path(workspace) / CONFIG_DIR_NAME / MEMORY_FILE_NAME


def read_memory(workspace: str | Path) -> str:
    """Return the previous-run note, or ``""`` when none exists."""
    try:
        return memory_path(workspace).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_memory(workspace: str | Path, outcome: str, summary: str) -> None:
    """Persist the run's outcome and final summary as the next run's memory.

    This file is injected into the *next* system prompt, so it gets the same
    credential redaction as the journal. The write is atomic (temp + replace)
    and serialised with the same advisory lock the journal uses, so a crash or
    a concurrent run cannot leave a truncated note or lose an update.
    """
    path = memory_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        f"outcome: {redact_text(str(outcome))}\n\n{redact_text(str(summary))}"
    ).strip() + "\n"
    temporary = path.with_name(path.name + ".tmp")
    with file_lock(path.with_name(path.name + ".lock")):
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
