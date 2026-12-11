#!/usr/bin/env python3
"""Write a file so a reader never sees half of it and a crash right after leaves the new file rather than an empty
one, which once emptied a synced record (2026-12-06). The morning decision report keeps its records and the mail
step its key and log this way."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

_ENCODING = "utf-8"
_TEMPORARY_SUFFIX = ".tmp"


def replace_file(path: Path, text: str) -> None:
    """Writes beside the target and renames over it; the new file is readable by its owner only, as mkstemp makes
    it, which also keeps a key written this way private."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=_TEMPORARY_SUFFIX)

    try:
        with os.fdopen(descriptor, "w", encoding=_ENCODING) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        sync_folder(path.parent)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def sync_folder(folder: Path) -> None:
    """Makes a rename in the folder durable, so a crash right after it keeps the new name."""
    descriptor = os.open(folder, os.O_RDONLY)

    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
