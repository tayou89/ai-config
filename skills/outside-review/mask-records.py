"""Mask the design-tool capture addresses that review records written before the review tools masked them still hold.

The review tools mask capture addresses as they write (2026-12-23); records written earlier, such as conversation texts
and review logs in the notes and work-data folders, still hold them. This finds, under each folder given, the regular
text files that hold one and masks only the addresses, with the same function the tools use, so a JSON line stays one
valid JSON line and no other text changes; bytes that are not UTF-8, as in a record cut into fixed-size chunks, stay as
they are. It never follows a link and leaves alone a file changed in the last ten minutes, which a running session may
still write, or one that changes while it is masked, naming and counting each, and counts a folder it cannot read as
a failure. A file is written through a temporary
file in its own folder and a rename, keeping its permissions and line endings, so no unmasked copy is kept. It prints
counts only, never a value. Without --apply it changes nothing and prints what it would change.

Usage: mask-records.py [--apply] <folder> [<folder> ...]
"""

import argparse
import contextlib
import os
import stat
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from secret_text import count_capture_addresses, mask_capture_addresses

ENCODING = "utf-8"
# Keeps bytes that are not UTF-8 through the read and the write unchanged.
UNDECODABLE_BYTES = "surrogateescape"
RECORD_SUFFIXES = frozenset({".md", ".log", ".txt", ".jsonl", ".json"})
RECENT_SECONDS = 600
TEMPORARY_PREFIX = ".mask-records-"
REFUSED_EXIT = 2
FAILED_EXIT = 1
LINK_REASON = "a link, not followed"
NOT_REGULAR_REASON = "not a regular file"
RECENT_REASON = "changed in the last ten minutes"
CHANGED_REASON = "changed while it was masked"
WRITE_FAILED_REASON = "could not be read or written"


@dataclass(frozen=True)
class FileState:
    """What tells a file apart from the one read: another writer that replaces or appends to it changes one of them."""

    inode: int
    modified: int
    size: int


@dataclass
class FolderTotals:
    folder: Path
    files: int = 0
    addresses: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    def add_skip(self, path: Path, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1
        print(f"{path}: skipped, {reason}")

    def has_failure(self) -> bool:
        return WRITE_FAILED_REASON in self.skipped or CHANGED_REASON in self.skipped


def list_candidate_files(folder: Path, totals: FolderTotals) -> Iterator[Path]:
    """A link to a folder is never entered, and is named and counted as a link to a file is; a folder that cannot be
    read is counted as a failure rather than passed over."""

    def count_unreadable(error: OSError) -> None:
        totals.add_skip(Path(error.filename or folder), WRITE_FAILED_REASON)

    for directory, folders, names in os.walk(folder, onerror=count_unreadable):
        for name in sorted(folders):
            if (Path(directory) / name).is_symlink():
                totals.add_skip(Path(directory) / name, LINK_REASON)
        for name in sorted(names):
            path = Path(directory) / name

            if path.suffix in RECORD_SUFFIXES:
                yield path


def read_state(path: Path) -> FileState:
    details = path.lstat()

    return FileState(details.st_ino, details.st_mtime_ns, details.st_size)


def read_text(path: Path) -> str:
    with open(path, encoding=ENCODING, errors=UNDECODABLE_BYTES, newline="") as reader:
        return reader.read()


def replace_file(path: Path, text: str, state: FileState) -> bool:
    """Writes only when the file is still the one read, and says whether it did; the temporary file is removed when
    the write fails or the file changed, so either leaves the record as it was."""
    mode = stat.S_IMODE(path.lstat().st_mode)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=TEMPORARY_PREFIX)

    try:
        with os.fdopen(descriptor, "w", encoding=ENCODING, errors=UNDECODABLE_BYTES, newline="") as writer:
            writer.write(text)
        os.chmod(temporary, mode)
        if read_state(path) == state:
            os.replace(temporary, path)
            return True
        else:
            os.unlink(temporary)
            return False
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def mask_folder(folder: Path, is_applied: bool, now: float) -> FolderTotals:
    totals = FolderTotals(folder)

    for path in list_candidate_files(folder, totals):
        try:
            mask_file(path, is_applied, now, totals)
        except OSError:
            totals.add_skip(path, WRITE_FAILED_REASON)
    return totals


def mask_file(path: Path, is_applied: bool, now: float, totals: FolderTotals) -> None:
    """A link or a special file such as a pipe is never opened, so the walk neither leaves the folder nor waits on
    one."""
    details = path.lstat()

    if stat.S_ISLNK(details.st_mode):
        totals.add_skip(path, LINK_REASON)
    elif not stat.S_ISREG(details.st_mode):
        totals.add_skip(path, NOT_REGULAR_REASON)
    elif now - details.st_mtime < RECENT_SECONDS:
        if count_capture_addresses(read_text(path)):
            totals.add_skip(path, RECENT_REASON)
    else:
        mask_regular_file(path, is_applied, totals)


def mask_regular_file(path: Path, is_applied: bool, totals: FolderTotals) -> None:
    state = read_state(path)
    text = read_text(path)
    addresses = count_capture_addresses(text)

    if addresses:
        if is_applied and not replace_file(path, mask_capture_addresses(text), state):
            totals.add_skip(path, CHANGED_REASON)
        else:
            totals.files += 1
            totals.addresses += addresses
            print(f"{path}: {addresses} addresses {'masked' if is_applied else 'to mask'}")


def describe_totals(totals: FolderTotals, is_applied: bool) -> str:
    verb = "masked" if is_applied else "to mask (dry run; add --apply to write)"
    skipped = "".join(f", {count} skipped ({reason})" for reason, count in sorted(totals.skipped.items()))

    return f"{totals.folder}: {totals.files} files, {totals.addresses} addresses {verb}{skipped}"


def check_folders(folders: list[Path]) -> None:
    """A folder given as a link is refused too, since the walk would follow it."""
    refused = [str(folder) for folder in folders if folder.is_symlink() or not folder.is_dir()]

    if refused:
        raise ValueError(f"Not a folder: {', '.join(refused)}")


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Mask capture addresses left in review records.")

    parser.add_argument("--apply", action="store_true", help="write the masked files; without it nothing changes")
    parser.add_argument("folders", nargs="+", type=Path, help="folders to look through, links not followed")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    arguments = parse_arguments(argv)
    now = time.time()

    try:
        check_folders(arguments.folders)
    except ValueError as error:
        print(f"mask-records: {error}", file=sys.stderr)
        return REFUSED_EXIT
    else:
        totals = [mask_folder(folder, arguments.apply, now) for folder in arguments.folders]

        print("\n".join(describe_totals(folder_totals, arguments.apply) for folder_totals in totals))
        return FAILED_EXIT if any(folder_totals.has_failure() for folder_totals in totals) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
