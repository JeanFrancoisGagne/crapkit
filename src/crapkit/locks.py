"""Process ownership for short operations on shared local files."""
from __future__ import annotations

from contextlib import contextmanager, suppress
import os
from pathlib import Path
from typing import BinaryIO

from .errors import ToolError

# POSIX removes a name while a process holds its file open; Windows refuses
# while any process has it open. So a POSIX holder removes its file before it
# unlocks, and a POSIX peer checks that its lock sits on the file the path names.
_UNLINK_WHILE_HELD = os.name != "nt"


class LockOpenError(ToolError):
    """The lock file or its parent folder could not be created or opened."""


@contextmanager
def exclusive_lock(path: Path, *, label: str, remove_on_release: bool = False):
    """Refuse peers without waiting. The lock file stays after release unless
    `remove_on_release`: then it goes, except on Windows while another process
    has it open, which leaves it for that process to lock."""
    owner = _held(path, label)
    try:
        yield
    finally:
        _release(owner, path if remove_on_release else None)


def _held(path: Path, label: str) -> BinaryIO:
    """`path`'s file, open and locked. A holder that removes its file on release
    can do so between this open and this lock, which would leave this lock on a
    file no name reaches while a peer locks a new one there: open again."""
    while True:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            owner = path.open("a+b")
        except OSError as exc:
            raise LockOpenError(f"cannot open {label} lock {path}: {exc}") from exc
        # Windows can lock beyond EOF. Writing a marker first would conflict
        # with a peer that already locked byte zero of an empty lock file.
        try:
            _lock(owner, True)
        except OSError as exc:
            owner.close()
            raise ToolError(f"{label} already in use; wait for its owner to finish") from exc
        if _names(owner, path):
            return owner
        owner.close()


def _names(owner: BinaryIO, path: Path) -> bool:
    """Whether `path` still names the file `owner` has open. Always so on
    Windows, where no process can remove a file this one has open."""
    try:
        named = os.stat(path)
    except FileNotFoundError:
        return False
    return not _UNLINK_WHILE_HELD or os.path.samestat(named, os.fstat(owner.fileno()))


def _release(owner: BinaryIO, path: Path | None) -> None:
    """Unlock and close `owner`, and remove `path` when one is given: on POSIX
    before the unlock, so only a peer that opened the old file can lock it and
    `_names` sends that peer back to the path; on Windows after the close."""
    before, after = (path, None) if _UNLINK_WHILE_HELD else (None, path)
    with owner:
        _remove(before)
        _lock(owner, False)
    _remove(after)


def _remove(path: Path | None) -> None:
    """FileNotFoundError: a later holder removed it. PermissionError: Windows,
    where another process has it open and takes the lock next."""
    if path is not None:
        with suppress(FileNotFoundError, PermissionError):
            path.unlink()


def _lock(owner: BinaryIO, take: bool) -> None:
    owner.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK if take else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(owner, (fcntl.LOCK_EX | fcntl.LOCK_NB) if take else fcntl.LOCK_UN)
