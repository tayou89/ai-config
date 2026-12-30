"""Whether a path is an ordinary file with one name, which the command reading and the Git folder checks share, so a
write through it changes no other file: neither a link nor a hard link another place also names (reviews of the
code, 2026-12-30)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

_SINGLE_NAME_COUNT = 1


def is_single_plain_file(path: Path | str) -> bool:
    """Whether a path is an ordinary file with one name; a missing path raises FileNotFoundError."""
    status = os.lstat(path)

    return stat.S_ISREG(status.st_mode) and status.st_nlink == _SINGLE_NAME_COUNT
