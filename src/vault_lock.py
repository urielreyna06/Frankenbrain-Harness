"""Cross-process writer lock for the vault (U-LOCK-01 / B13).

``_vault.atomic_write_text`` gives filesystem-level atomicity: a reader never
sees a half-written note. What it cannot give is *sequence* atomicity. The
write guard reads HEAD, checks the target for local modifications, and only
then replaces the file. Between the check and the replace another process can
commit, or stage an edit, and the guard's answer is already stale by the time
it acts on it.

That window is the whole defect. This module closes it by serialising the
entire check-then-write sequence across processes.

Why a kernel lock and not a PID file: the kernel drops the lock when the
holding process dies, however it dies. A PID file outlives a ``kill -9`` and
wedges every later writer until somebody deletes it by hand -- trading a rare
race for a routine deadlock.

The lock file is never unlinked. Deleting it would reintroduce a race: another
process can be holding a descriptor to the old inode while a third creates a
new one, and the two would lock different files while believing otherwise.
"""

from __future__ import annotations

import errno
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from src.file_lock import lock_exclusive, unlock

LOCK_RELATIVE_PATH = Path(".frankenbrain") / "writer.lock"
"""Gitignored, so the lock never becomes a tracked file or a merge conflict."""

DEFAULT_TIMEOUT_SECONDS = 10.0
"""Long enough for a slow commit to finish, short enough that a wedged writer
surfaces as an error instead of a hang."""

_POLL_SECONDS = 0.05
"""flock's blocking mode cannot be interrupted by a timeout, so we poll the
non-blocking variant. Small enough that a released lock is picked up promptly."""


class LockTimeout(TimeoutError):
    """Another process held the writer lock for longer than the timeout."""

    def __init__(self, vault: Path, timeout: float) -> None:
        self.vault = vault
        self.timeout = timeout
        super().__init__(
            f"Could not acquire the vault writer lock for {vault} "
            f"within {timeout:g}s. Another process is writing. "
            f"Retry; if it persists, look for a stuck writer."
        )


def lock_path_for(vault: Path) -> Path:
    """Where the lock file for *vault* lives."""
    return vault / LOCK_RELATIVE_PATH


@contextmanager
def writer_lock(
    vault: Path, timeout: float = DEFAULT_TIMEOUT_SECONDS
) -> Iterator[Path]:
    """Hold the exclusive writer lock for *vault* for the duration of the block.

    Raises:
        LockTimeout: another process still held the lock when *timeout* expired.
    """
    path = lock_path_for(vault)
    path.parent.mkdir(parents=True, exist_ok=True)

    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                lock_exclusive(descriptor, blocking=False)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise LockTimeout(vault, timeout) from exc
                time.sleep(_POLL_SECONDS)

        try:
            yield path
        finally:
            unlock(descriptor)
    finally:
        os.close(descriptor)
