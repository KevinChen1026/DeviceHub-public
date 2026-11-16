"""One process at a time may own the database file.

The server holds an operating-system lock on `<database>.lock` for as long as
it runs; `devicehub-admin restore` takes the same lock before it swaps the
database file. Whoever comes second is refused. The lock belongs to the open
file, so the system drops it when the process ends, however it ends: there is
no stale lock to clean up after a crash or a power cut.
"""

import sys
from pathlib import Path
from typing import BinaryIO


class DatabaseInUse(Exception):
    """Another process holds the lock."""


def lock_path(db_path: Path) -> Path:
    """`<database>.lock` beside the real database file.

    Symbolic links are resolved first: the server and `devicehub-admin` may be
    given the path through different links (or one through a link and one
    without), and must still lock the same file.
    """
    real = db_path.resolve()
    return real.with_name(real.name + ".lock")


def acquire(db_path: Path) -> BinaryIO:
    """Take the lock without waiting. Keep the returned file open to hold it."""
    path = lock_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise DatabaseInUse(str(path)) from None
    return handle


def release(handle: BinaryIO) -> None:
    handle.close()
