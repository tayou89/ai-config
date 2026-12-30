#!/usr/bin/env python3
"""Write a file so a reader never sees half of it and a crash right after leaves the new file rather than an empty
one, which once emptied a synced record (2026-12-06). The morning decision report keeps its records and the mail
step its key and log this way."""

from __future__ import annotations

import errno
import os
import stat
import tempfile
from pathlib import Path

_ENCODING = "utf-8"
_TEMPORARY_SUFFIX = ".tmp"
_NO_FOLLOW_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
# An open that refuses a link reports ELOOP on Linux and macOS and EMLINK on FreeBSD.
_LINK_REFUSED_ERRORS = frozenset({errno.ELOOP, errno.EMLINK})


def replace_file(path: Path, text: str) -> None:
    """Writes beside the target and renames over it; the new file is readable by its owner only, as mkstemp makes
    it, which also keeps a key written this way private."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = _write_temporary(path, text.encode(_ENCODING))

    try:
        os.replace(temporary, path)
        sync_folder(path.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def replace_file_if_unchanged(path: Path, expected: bytes, data: bytes) -> bool:
    """Replaces an ordinary file another writer may change only while it still holds the bytes the caller read,
    keeping its permission bits; False, leaving it as it is, when it changed or is no ordinary file, which keeps a
    link from turning into a file. A write between this last comparison and the rename is not seen."""
    current = _read_ordinary_file(path)

    if current is None or current[0] != expected:
        return False
    else:
        temporary = _write_temporary(path, data)

        try:
            os.chmod(temporary, current[1])
            return _replace_if_equal(path, temporary, expected)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


def _write_temporary(path: Path, data: bytes) -> Path:
    """A synced file beside the target, owner-only as mkstemp makes it, removed again when writing it fails."""
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=_TEMPORARY_SUFFIX)
    temporary = Path(name)

    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    else:
        return temporary


def _replace_if_equal(path: Path, temporary: Path, expected: bytes) -> bool:
    latest = _read_ordinary_file(path)

    if latest is not None and latest[0] == expected:
        os.replace(temporary, path)
        sync_folder(path.parent)
        return True
    else:
        temporary.unlink()
        return False


def read_ordinary_bytes(path: Path) -> bytes | None:
    """The bytes of an ordinary file, read without following a link; None for a link or anything else."""
    ordinary = _read_ordinary_file(path)

    return ordinary[0] if ordinary is not None else None


def _read_ordinary_file(path: Path) -> tuple[bytes, int] | None:
    """The bytes and permission bits of an ordinary file, read without following a link; None for anything else,
    also when the file turns into a link between the look and the open."""
    if stat.S_ISREG(os.lstat(path).st_mode):
        try:
            descriptor = os.open(path, _NO_FOLLOW_READ_FLAGS)
        except OSError as error:
            if error.errno in _LINK_REFUSED_ERRORS:
                return None
            else:
                raise
        else:
            with os.fdopen(descriptor, "rb") as handle:
                details = os.fstat(handle.fileno())

                return (handle.read(), stat.S_IMODE(details.st_mode)) if stat.S_ISREG(details.st_mode) else None
    else:
        return None


def sync_folder(folder: Path) -> None:
    """Makes a rename in the folder durable, so a crash right after it keeps the new name."""
    descriptor = os.open(folder, os.O_RDONLY)

    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
