#!/usr/bin/env python3
"""Keep a daily copy of the notes, the session bulletin, and every project's memory notes on this Mac, the newest 30.

The notes are what sessions leave for later and the memories what they recall, and both are written by many sessions at
once, so a bad write or a wrong cleanup can reach them before anyone sees it. Each copy is written under a temporary
name, read back whole, and only then given its dated name, so a failed run never replaces a good one and a second run
the same day replaces that day's copy only with one that read back whole; a failure is announced on the bulletin. The copy stays on this Mac: it covers a wrong change, not the Mac's loss, for which
an outside copy (an external drive or a cloud backup) is the user's decision. It ran as a bash script on the Linux
laptop until 2026-12-17 (plan-new-mac-schedules.md v2); the scheduled-jobs tool starts it in an Orca tab, since a job
launchd starts directly cannot read the Documents folder.
"""

from __future__ import annotations

import contextlib
import fcntl
import gzip
import io
import os
import sys
import tarfile
from collections.abc import Generator, Iterator
from datetime import date, datetime
from pathlib import Path

from cache_folders import is_tagged_cache

_HOME = Path(os.environ.get("NOTES_SNAPSHOT_HOME", Path.home()))
_SNAPSHOT_DIRECTORY = Path(os.environ.get("NOTES_SNAPSHOT_DIR", _HOME / "backups/notes-snapshots"))
_BULLETIN_FILE = Path(
    os.environ.get(
        "NOTES_SNAPSHOT_BULLETIN", _HOME / "Library/Application Support/Claude/side-session-notes/bulletin.md"
    ),
)
_NOTES_FOLDER = Path("Documents/session-notes")
_BULLETIN_FOLDER = Path("Library/Application Support/Claude/side-session-notes")
_MEMORY_PATTERN = ".claude/projects/*/memory"
_PYTHON_CACHE_FOLDER = "__pycache__"
_KEEP_COUNT = 30
_SNAPSHOT_PREFIX = "notes-"
_SNAPSHOT_SUFFIX = ".tar.gz"
_PARTIAL_PREFIX = ".partial-"
_LOCK_FILE = ".lock"
_FOLDER_MODE = 0o700
_FILE_MODE = 0o600
_READ_CHUNK_BYTES = 1 << 20
_ENCODING = "utf-8"
_DETAIL_REFERENCE = "자세히: python3 ~/.claude/scripts/scheduled-jobs.py status notes-snapshot"


class _SnapshotError(Exception):
    """A copy that could not be made whole; the copies made before stay as they are."""


def main() -> int:
    try:
        with _hold_snapshot_lock():
            target = _make_snapshot()

            _remove_old_snapshots()
            print(f"사본을 만들었습니다: {target}")
            return 0
    except BlockingIOError:
        print("다른 노트 사본이 아직 만들어지는 중이라 이번에는 건너뜁니다.", file=sys.stderr)
        return 1
    except (_SnapshotError, OSError, tarfile.TarError) as error:
        _announce_failure(str(error))
        return 1


@contextlib.contextmanager
def _hold_snapshot_lock() -> Generator[None, None, None]:
    """Two runs at once would remove each other's half-written copy."""
    _SNAPSHOT_DIRECTORY.mkdir(parents=True, exist_ok=True)
    _SNAPSHOT_DIRECTORY.chmod(_FOLDER_MODE)
    with (_SNAPSHOT_DIRECTORY / _LOCK_FILE).open("a", encoding=_ENCODING) as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _make_snapshot() -> Path:
    sources = _list_sources()
    partial = _SNAPSHOT_DIRECTORY / f"{_PARTIAL_PREFIX}{os.getpid()}{_SNAPSHOT_SUFFIX}"
    target = _SNAPSHOT_DIRECTORY / f"{_SNAPSHOT_PREFIX}{date.today().isoformat()}{_SNAPSHOT_SUFFIX}"

    _remove_partial_copies()
    try:
        _write_archive(partial, sources)
        _check_archive(partial)
        partial.replace(target)
        return target
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def _list_sources() -> list[Path]:
    """The notes must be there and hold a note outside the caches: a copy without one would push a good one out of the
    30 kept."""
    notes = _HOME / _NOTES_FOLDER

    if notes.is_dir() and any(path.is_file() for path in _iterate_files([notes])):
        others = [_HOME / _BULLETIN_FOLDER, *sorted(_HOME.glob(_MEMORY_PATTERN))]

        return [notes, *(path for path in others if path.is_dir())]
    else:
        raise _SnapshotError(f"노트 폴더({notes})가 없거나 비어 있어 사본을 만들지 않음")


def _write_archive(partial: Path, sources: list[Path]) -> None:
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE)

    with os.fdopen(descriptor, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as archive:
        for path in _iterate_files(sources):
            _add_file(archive, path)


def _iterate_files(sources: list[Path]) -> Iterator[Path]:
    """Each folder and file under the sources, links as links, leaving out the caches below them that tools make again;
    sessions keep writing while this reads."""
    for source in sources:
        yield source
        for folder, folder_names, file_names in os.walk(source):
            folder_names[:] = sorted(name for name in folder_names if not _is_cache_folder(Path(folder) / name))
            for name in [*folder_names, *sorted(file_names)]:
                yield Path(folder) / name


def _is_cache_folder(folder: Path) -> bool:
    """A link is copied as a link, whatever its name or target."""
    return (folder.name == _PYTHON_CACHE_FOLDER and not folder.is_symlink()) or is_tagged_cache(folder)


def _add_file(archive: tarfile.TarFile, path: Path) -> None:
    """A file removed between the listing and the read is left out rather than failing the day's copy. A file's bytes
    are read before its header is written, so one a session shortens meanwhile goes in as read rather than breaking
    the archive, which tarfile's add would do once the file ends before the size it noted."""
    try:
        info = archive.gettarinfo(str(path), arcname=str(path.relative_to(_HOME)))

        if info.isreg():
            content = path.read_bytes()
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        else:
            archive.addfile(info)
    except FileNotFoundError:
        print(f"읽는 사이 사라져 넣지 않음: {path}", file=sys.stderr)


def _check_archive(partial: Path) -> None:
    """Reads the copy back to the end, so the gzip check and every member header are checked before it is named."""
    with gzip.open(partial, "rb") as stream:
        while stream.read(_READ_CHUNK_BYTES):
            continue
    with tarfile.open(partial, mode="r:gz") as archive:
        members = archive.getmembers()

    if not members:
        raise _SnapshotError("만든 사본이 비어 있음")


def _remove_partial_copies() -> None:
    """Left by a run that stopped midway; the lock shows no other run is writing one."""
    for partial in _SNAPSHOT_DIRECTORY.glob(f"{_PARTIAL_PREFIX}*{_SNAPSHOT_SUFFIX}"):
        partial.unlink(missing_ok=True)


def _remove_old_snapshots() -> None:
    snapshots = sorted(_SNAPSHOT_DIRECTORY.glob(f"{_SNAPSHOT_PREFIX}*{_SNAPSHOT_SUFFIX}"), reverse=True)

    for snapshot in snapshots[_KEEP_COUNT:]:
        snapshot.unlink()


def _announce_failure(detail: str) -> None:
    """Auxiliary: the failure is already the result; a bulletin that cannot be written is only printed."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    line = f"- {now} · 노트 날마다 사본 실패 · {detail}(전에 만든 사본은 그대로) · {_DETAIL_REFERENCE}\n"

    print(f"실패: {detail}", file=sys.stderr)
    try:
        _BULLETIN_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _BULLETIN_FILE.open("a", encoding=_ENCODING) as handle:
            handle.write(line)
    except OSError as error:
        print(f"게시판에 쓰지 못했습니다: {error}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
