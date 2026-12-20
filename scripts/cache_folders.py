"""Folders a tool marks as a cache it can make again, by the Cache Directory Tagging Specification (bford.info/cachedir,
read 2026-11-30): an ordinary file, not a link, named CACHEDIR.TAG whose first 43 bytes are the signature. GNU tar's
--exclude-caches-all, borg, and restic skip the same folders, and ruff, mypy, and pytest write the tag, so the worktree
cleanup removes such a folder and the daily notes copy leaves it out.
"""

from __future__ import annotations

import stat
from pathlib import Path

CACHE_TAG_FILE = "CACHEDIR.TAG"
CACHE_TAG_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"


def is_cache_tag(path: Path) -> bool:
    """The specification requires an ordinary file, not a link, whose first 43 bytes are the signature."""
    try:
        return stat.S_ISREG(path.lstat().st_mode) and _read_start(path, len(CACHE_TAG_SIGNATURE)) == CACHE_TAG_SIGNATURE
    except OSError:
        return False


def is_tagged_cache(folder: Path) -> bool:
    """A folder, not a link to one, that holds a cache tag."""
    try:
        return stat.S_ISDIR(folder.lstat().st_mode) and is_cache_tag(folder / CACHE_TAG_FILE)
    except OSError:
        return False


def _read_start(path: Path, size: int) -> bytes:
    with path.open("rb") as opened:
        return opened.read(size)
