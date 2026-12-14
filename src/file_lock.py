"""Exclusive descriptor locks using the platform's real kernel mechanism."""

from __future__ import annotations

import errno
import os
import time

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None

if fcntl is None and msvcrt is None:
    raise ImportError(
        "A real lock requires fcntl or msvcrt; refusing to write unprotected."
    )

_RETRY_SECONDS = 0.05
_CONTENTION_ERRORS = (errno.EACCES, errno.EAGAIN, errno.EDEADLK)


def lock_exclusive(descriptor: int, *, blocking: bool = True) -> None:
    """Acquire an exclusive lock, propagating contention when nonblocking."""
    if fcntl is not None:
        mode = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(descriptor, mode)
        return

    mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
    while True:
        os.lseek(descriptor, 0, os.SEEK_SET)
        try:
            msvcrt.locking(descriptor, mode, 1)
            return
        except OSError as exc:
            # LK_LOCK gives up after ~10s; blocking callers must keep waiting.
            if not blocking or exc.errno not in _CONTENTION_ERRORS:
                raise
            time.sleep(_RETRY_SECONDS)


def unlock(descriptor: int) -> None:
    """Release the same region even if the caller moved the file position."""
    if fcntl is not None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    else:
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
