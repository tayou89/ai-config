"""Add an entry to the shared session bulletin, which the bulletin hook shows every session once.

The hook reads the bulletin as a Markdown list whose entries are lines starting with "- ", so an entry is joined into
one line and starts on a line of its own even when the last writer left none: an entry split over lines shows only its
first line, and one glued to the end of another does not show at all. Every writer of the bulletin goes through
here so no writer misses that, and the scheduled jobs keep the minute stamp of their own records in the same form.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

BULLETIN_PATH = Path("Library") / "Application Support" / "Claude" / "side-session-notes" / "bulletin.md"
MINUTE_FORMAT = "%Y-%m-%d %H:%M"
_ENCODING = "utf-8"
_ENCODING_ERRORS = "replace"
_LINE_BREAK = b"\n"


def add_bulletin_line(bulletin: Path, text: str) -> bool:
    """Auxiliary: False, with the reason on the error output, when the entry could not be written, so the job that
    reports goes on. A character UTF-8 cannot hold, as an error message about an undecodable file name carries, is
    replaced rather than failing the entry. The entry is synced, since a job may stop with the computer right after it
    reports."""
    try:
        entry = f"- {make_minute_stamp()} · {' '.join(text.split())}\n".encode(_ENCODING, _ENCODING_ERRORS)

        bulletin.parent.mkdir(parents=True, exist_ok=True)
        with bulletin.open("a+b") as handle:
            handle.write(_LINE_BREAK + entry if _is_last_line_open(handle) else entry)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except OSError as error:
        print(f"게시판({bulletin})에 줄을 쓰지 못했습니다: {error}", file=sys.stderr)
        return False


def make_minute_stamp() -> str:
    return datetime.now().strftime(MINUTE_FORMAT)


def _is_last_line_open(handle: BinaryIO) -> bool:
    """A file opened to append writes at its end wherever it was read, so reading its last byte moves nothing."""
    size = handle.seek(0, os.SEEK_END)

    if size > 0:
        handle.seek(size - 1)
        return handle.read(1) != _LINE_BREAK
    else:
        return False
