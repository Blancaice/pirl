"""Advisory inter-process lock for read-modify-write state files.

The skill registry is a small JSON sidecar that several processes can touch
(``run`` updating utility stats while a human runs ``activate``). Writes are
already atomic via ``os.replace``; the lock closes the lost-update window
between the read and the write. It degrades to a no-op on hosts without
``fcntl`` (Windows), where the old single-process assumption still applies.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Iterator

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX hosts
    fcntl = None


@contextlib.contextmanager
def file_lock(path: str | Path) -> Iterator[None]:
    """Hold an exclusive advisory lock on ``path`` for the ``with`` block."""
    if fcntl is None:
        yield
        return
    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
